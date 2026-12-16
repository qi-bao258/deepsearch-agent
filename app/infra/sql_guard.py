"""
SQL 安全护栏

大模型生成的 SQL 与其参数本质上不可信。本模块在 SQL 抵达数据库之前提供
一组确定性规则作为程序化防线——Prompt 约束是"建议"，程序化校验才是"边界"。

提供两级校验：
1. guard_sql(sql)          —— 校验整条语句：只放行 SELECT/WITH，
                              拒绝多语句与写操作，强制 LIMIT
2. guard_identifier(name)  —— 校验表名/字段名：只允许字母数字下划线

第二级不可省略：`SELECT * FROM {table_name}` 这类语句无法靠整句校验兜住，
因为表名本身就是拼接进 SQL 的自由文本。

注释处理（对应上线审计 P1-1）：
`SELECT * FROM t -- limit 5` 会骗过"是否已有 LIMIT"的判断——正则命中了注释里
的 limit，真实执行的语句却没有行数约束。因此校验与执行都以**剥离注释后**的
语句为准：注释不携带语义，剥离不改变执行结果，却让所有绕过手段失效。
"""

import re
from dataclasses import dataclass
from typing import Final

# 只放行查询语句
_ALLOWED_PREFIXES: Final[tuple[str, ...]] = ("select", "with")

# 命中任意一项即拒绝
_FORBIDDEN_KEYWORDS: Final[tuple[str, ...]] = (
    "insert",
    "update",
    "delete",
    "drop",
    "truncate",
    "alter",
    "create",
    "replace",
    "grant",
    "revoke",
    "rename",
    "load_file",
    "outfile",
    "dumpfile",
    "into outfile",
    "for update",
    "lock in share mode",
    # 慢查询函数：SELECT SLEEP(n)/BENCHMARK(...) 不写数据，但能拖死连接
    "sleep",
    "benchmark",
)

# 合法标识符：字母或下划线开头，后接字母数字下划线，最长 64 字符
_IDENTIFIER_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"
)

_DEFAULT_MAX_ROWS: Final[int] = 1000
_DEFAULT_MAX_LENGTH: Final[int] = 20_000


class SQLGuardError(ValueError):
    """SQL 未通过安全校验时抛出"""


@dataclass(frozen=True)
class GuardedSQL:
    """护栏处理结果"""

    sql: str
    limit_injected: bool


def _normalize(sql: str) -> str:
    """去掉首尾空白与结尾分号"""
    return sql.strip().rstrip(";").strip()


def _strip_string_literals(sql: str) -> str:
    """
    把字符串字面量折叠成占位符再做关键字扫描。

    否则 `WHERE name = 'delete'` 这种合法查询会因值含 delete 被误杀，
    而 `; DROP TABLE x` 这类真实注入仍能被识别。
    """
    return re.sub(r"'[^']*'|\"[^\"]*\"", "''", sql)


def _strip_comments(sql: str) -> str:
    """
    剥离 SQL 注释（-- 行注释与 /* */ 块注释），保留字符串字面量。

    字符串里的 `--` 不是注释（`WHERE name = 'a--b'` 必须原样保留），
    因此不能简单用正则全局替换——这里用单趟扫描跟踪引号状态。
    剥离注释不改变语句语义，却让"把 LIMIT 藏进注释"这类绕过手段失效。
    """
    out: list[str] = []
    i, n = 0, len(sql)
    in_single = in_double = False

    while i < n:
        char = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_single or in_double:
            # 引号内：一切字符原样保留，直到闭合引号（含 '' 转义）
            if in_single and char == "'":
                if nxt == "'":
                    out.append("''")
                    i += 2
                    continue
                in_single = False
            elif in_double and char == '"':
                if nxt == '"':
                    out.append('""')
                    i += 2
                    continue
                in_double = False
            out.append(char)
            i += 1
            continue

        if char == "'":
            in_single = True
            out.append(char)
            i += 1
        elif char == '"':
            in_double = True
            out.append(char)
            i += 1
        elif char == "-" and nxt == "-":
            # 行注释：跳到行尾，用空格占位避免前后 token 粘连
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
        elif char == "/" and nxt == "*":
            # 块注释：跳到 */ 结束（未闭合时跳到串尾）
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            out.append(" ")
        else:
            out.append(char)
            i += 1

    return "".join(out)


def guard_identifier(name: str, *, kind: str = "标识符") -> str:
    """
    校验表名 / 字段名，拒绝任何可能改变语句结构的字符。

    :param name: 待校验的标识符
    :param kind: 错误信息中的名称，便于定位是表名还是字段名
    :return: 通过校验的标识符
    :raises SQLGuardError: 为空或含非法字符
    """
    if not name or not isinstance(name, str):
        raise SQLGuardError(f"{kind}为空")

    candidate = name.strip()
    if not _IDENTIFIER_PATTERN.match(candidate):
        raise SQLGuardError(f"{kind}含非法字符：{name!r}（仅允许字母、数字、下划线）")

    return candidate


def guard_sql(
    sql: str,
    max_rows: int = _DEFAULT_MAX_ROWS,
    max_length: int = _DEFAULT_MAX_LENGTH,
) -> GuardedSQL:
    """
    对 SQL 做安全校验与行数约束。

    :param sql: 待校验的 SQL 文本
    :param max_rows: 允许返回的最大行数，超过则收紧
    :param max_length: 允许的最大语句长度（字符）
    :return: 处理后的 GuardedSQL
    :raises SQLGuardError: 语句类型非法、含禁止关键字、多语句或超长
    """
    if not sql or not sql.strip():
        raise SQLGuardError("SQL 语句为空")

    # 执行版语句先剥离注释：注释不携带语义，剥离后所有校验都无法被注释欺骗
    normalized = _normalize(sql)
    no_comments = _strip_comments(normalized)
    scanned = _strip_string_literals(no_comments)

    if len(scanned) > max_length:
        raise SQLGuardError(f"SQL 语句过长（{len(scanned)} 字符，上限 {max_length}）")

    if ";" in scanned:
        raise SQLGuardError("检测到多语句拼接，已拒绝执行")

    lowered = scanned.lower().strip()
    if not lowered:
        raise SQLGuardError("SQL 语句为空或只包含注释")
    if not any(lowered.startswith(p) for p in _ALLOWED_PREFIXES):
        first_word = normalized.split()[0] if normalized.split() else "空语句"
        raise SQLGuardError(f"仅允许执行查询语句，当前语句以 `{first_word}` 开头")

    for keyword in _FORBIDDEN_KEYWORDS:
        # 词边界匹配，避免 update_time 这类字段名被误判
        if re.search(rf"\b{re.escape(keyword)}\b", lowered):
            raise SQLGuardError(f"SQL 中包含被禁止的关键字：{keyword}")

    # LIMIT 判定也基于剥离注释后的语句：
    # `SELECT * FROM t -- limit 5` 不会再命中注释里的 limit 而跳过注入
    existing = re.search(
        r"\blimit\s+(\d+)\s*$", no_comments.strip(), flags=re.IGNORECASE
    )
    if existing is None:
        return GuardedSQL(
            sql=f"{no_comments.strip()} LIMIT {max_rows}", limit_injected=True
        )

    if int(existing.group(1)) <= max_rows:
        return GuardedSQL(sql=no_comments.strip(), limit_injected=False)

    clamped = re.sub(
        r"\blimit\s+\d+\s*$",
        f"LIMIT {max_rows}",
        no_comments.strip(),
        flags=re.IGNORECASE,
    )
    return GuardedSQL(sql=clamped, limit_injected=True)
