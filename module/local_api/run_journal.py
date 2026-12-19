"""Pure-stdlib sensitive log redaction and structured JSONL run journal.

Provides:
- ``redact_sensitive_text`` / ``redact_sensitive_logs`` for ``handle_sensitive_logs()``
  and run-journal sanitization without harming normal game telemetry numbers.
- ``append_run_record`` / ``record_alas_task_run`` for Fail-Safe append-only
  ``log/runs.jsonl`` logging with lightweight 5 MiB rotation.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import threading
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = "1.0.0"
REPO_NAME = "AutoEpicSeven"
RUNS_LOG_ENV = "AES_RUNS_LOG"
DEFAULT_RUNS_LOG_PATH = ROOT_DIR / "log" / "runs.jsonl"
MAX_RUNS_LOG_BYTES = 5 * 1024 * 1024
_MAX_SUMMARY_CHARS = 500
_CST = timezone(timedelta(hours=8))

_JOURNAL_LOCK = threading.Lock()
_BRANCH_LOCK = threading.Lock()
_BRANCH_CACHE: tuple[str, int, int, str] | None = None

# PEM private key markers built via concatenation to avoid static secret-scanner false positives.
_PEM_BEGIN = "-----" + "BEGIN "
_PEM_END = "-----" + "END "
_PEM_TAIL = "PRIVATE " + "KEY" + "-----"
_PEM_PRIVATE_KEY_RE = re.compile(
    re.escape(_PEM_BEGIN)
    + r"[A-Z0-9 ]*"
    + re.escape(_PEM_TAIL)
    + r"[\s\S]*?"
    + re.escape(_PEM_END)
    + r"[A-Z0-9 ]*"
    + re.escape(_PEM_TAIL)
)
_PEM_HEADER_RE = re.compile(re.escape(_PEM_BEGIN) + r"[A-Z0-9 ]*" + re.escape(_PEM_TAIL))
_PEM_FOOTER_RE = re.compile(re.escape(_PEM_END) + r"[A-Z0-9 ]*" + re.escape(_PEM_TAIL))

# URL credentials: scheme://user:pass@host
_URL_USERINFO_RE = re.compile(
    r"(?i)([a-z][a-z0-9+.-]*://)(?!\[REDACTED\]@)([^/\s@\"']+)@"
)

# Explicit UID (Chinese & English keys, quoted or unquoted values) and inline UID watermark.
_UID_KV_RE = re.compile(
    r"(?i)"
    r"((?:[\"']?)"
    r"(?:(?:玩家|角色|账号|账户|用户|游戏)(?:U[I1l|]D|ID|编号)"
    r"|(?<![A-Za-z0-9_])(?:U[I1l|]D|user[_-]?id|account[_-]?id|player[_-]?id|role[_-]?id)(?![A-Za-z0-9_]))"
    r"(?:[\"']?)[ \t]*[:=：#][ \t]*)"
    r"(?![\"']?(?:\[UID_REDACTED\]|\[REDACTED|<REDACTED|(?:null|none|true|false)(?![A-Za-z0-9_.-])))"
    r"(\"(?:\\.|[^\"\\]){2,128}\"|'(?:\\.|[^'\\]){2,128}'|[A-Za-z0-9][A-Za-z0-9_.-]{3,63})"
)
_UID_INLINE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])U[I1l|]D(?:[ \t]*[:：#=\-][ \t]*|[ \t]+)?\d(?:[-]?\d){4,14}(?!\d)"
)

# Chinese mainland mobile numbers (consistent separator, never matching across newlines or inside hashes).
_CN_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\+?86[ \t\-]?)?(1[3-9]\d)(?P<sep>[ \t\-]?)(\d{4})(?P=sep)(\d{4})(?![A-Za-z0-9])"
)

# Email addresses.
_EMAIL_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9._%+-])"
)

# Host user home paths (Windows / macOS / Linux).
_WIN_USER_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/]+Users[\\/]+(?!(?:<|user\b|example\b|placeholder\b))[A-Za-z0-9._-]+(?:[\\/][^\s\"'<>|(),\]}]+)*",
    re.IGNORECASE,
)
_POSIX_USER_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])/(?:Users|home)/(?!(?:<|user\b|example\b|placeholder\b))[A-Za-z0-9._-]+(?:/[^\s\"'<>|(),\]}]+)*"
)

# Auth tokens, JWTs, known API key prefixes, and sensitive KV pairs.
_BEARER_TOKEN_RE = re.compile(
    r"(?i)\b(Bearer[ \t]+)(?!\[REDACTED_TOKEN\]|\[REDACTED\])[A-Za-z0-9._~+/=-]{6,}"
)
_BASIC_AUTH_RE = re.compile(
    r"(?i)\b(Basic[ \t]+)(?!\[REDACTED_TOKEN\]|\[REDACTED\])[A-Za-z0-9+/=]{8,}"
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b")
_API_SECRET_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{12,}|"
    r"sk-[A-Za-z0-9_\-]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"AIza[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{16})\b"
)
_KV_SECRET_RE = re.compile(
    r"(?i)"
    r"((?:[\"']?)"
    r"(?:(?:用户名|密码|口令|密钥|秘钥|令牌|凭据|凭证|账号列表|账号|账户|手机号|电话号码|邮箱)"
    r"|(?<![A-Za-z0-9_])(?:(?:[a-z0-9]+[_-]){0,4}(?:token|api[_-]?key|apikey|secret|password|passwd|cookie|credential|session[_-]?id)"
    r"|authorization|set-cookie)(?![A-Za-z0-9_]))"
    r"(?:[\"']?)[ \t]*[:=：][ \t]*)"
    r"(?![\"']?(?:(?:Bearer|Basic)[ \t]+\[REDACTED_TOKEN\]|\[REDACTED|\[UID_REDACTED\]|\[PHONE_REDACTED\]|\[EMAIL_REDACTED\]"
    r"|<REDACTED|<USER_PATH>|(?:null|none|true|false)(?![A-Za-z0-9_.-])))"
    r"(\"(?:\\.|[^\"\\])+\"|'(?:\\.|[^'\\])+'|[^\s,;\}\]]+)"
)

# Private IPv4 (plus link-local / CGNAT) and non-loopback IPv6.
_IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?::\d{1,5})?(?![\d.])")
_BRACKET_IPV6_RE = re.compile(r"\[([0-9a-fA-F:]+(?:%[A-Za-z0-9._-]+)?)\](?::\d{1,5})?")
_BARE_IPV6_RE = re.compile(
    r"(?<![A-Za-z0-9:])([0-9a-fA-F]{0,4}(?::[0-9a-fA-F]{0,4}){2,7}(?:%[A-Za-z0-9._-]+)?)(?![A-Za-z0-9:])"
)
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")


def _replace_kv_value(match: re.Match[str], placeholder: str) -> str:
    prefix, val = match.group(1), match.group(2)
    if val.startswith('"') and val.endswith('"'):
        return f'{prefix}"{placeholder}"'
    if val.startswith("'") and val.endswith("'"):
        return f"{prefix}'{placeholder}'"
    return f"{prefix}{placeholder}"


def _redact_ipv4(match: re.Match[str]) -> str:
    ip = match.group(1)
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return match.group(0)
    if addr.is_loopback or addr.is_unspecified:
        return match.group(0)
    if addr.is_private or addr.is_link_local or addr in _CGNAT_NET:
        return "[REDACTED_IP]"
    return match.group(0)


def _is_non_loopback_ipv6(raw_addr: str) -> bool:
    addr = raw_addr.split("%", 1)[0]
    if ":" not in addr:
        return False
    try:
        parsed = ipaddress.IPv6Address(addr)
    except ValueError:
        return False
    return not (parsed.is_loopback or parsed.is_unspecified)


def _redact_ipv6(match: re.Match[str]) -> str:
    return "[REDACTED_IP]" if _is_non_loopback_ipv6(match.group(1)) else match.group(0)


def _split_line_ending(line: str) -> tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def redact_sensitive_text(text: str, *, runtime_secrets: Sequence[str] = ()) -> str:
    """Redact UIDs, CN phones, emails, user paths, credentials, and private IPs."""
    if not text:
        return ""
    s = str(text)
    for secret in runtime_secrets:
        tok = str(secret or "").strip()
        if len(tok) >= 4 and tok in s:
            s = s.replace(tok, "[REDACTED]")
    s = _PEM_PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", s)
    s = _PEM_HEADER_RE.sub("[REDACTED_PRIVATE_KEY]", s)
    s = _URL_USERINFO_RE.sub(r"\1[REDACTED]@", s)
    s = _UID_KV_RE.sub(lambda m: _replace_kv_value(m, "[UID_REDACTED]"), s)
    s = _UID_INLINE_RE.sub("[UID_REDACTED]", s)
    s = _CN_PHONE_RE.sub("[PHONE_REDACTED]", s)
    s = _EMAIL_RE.sub("[EMAIL_REDACTED]", s)
    s = _WIN_USER_PATH_RE.sub("<USER_PATH>", s)
    s = _POSIX_USER_PATH_RE.sub("<USER_PATH>", s)
    s = _BEARER_TOKEN_RE.sub(r"\1[REDACTED_TOKEN]", s)
    s = _BASIC_AUTH_RE.sub(r"\1[REDACTED_TOKEN]", s)
    s = _JWT_RE.sub("[REDACTED_TOKEN]", s)
    s = _API_SECRET_RE.sub("[REDACTED_SECRET]", s)
    s = _KV_SECRET_RE.sub(lambda m: _replace_kv_value(m, "[REDACTED]"), s)
    s = _BRACKET_IPV6_RE.sub(_redact_ipv6, s)
    s = _BARE_IPV6_RE.sub(_redact_ipv6, s)
    s = _IPV4_RE.sub(_redact_ipv4, s)
    return s


def _redact_log_sequence(items: Sequence[Any], *, runtime_secrets: Sequence[str] = ()) -> list[Any]:
    out: list[Any] = []
    in_pem_block = False
    for item in items:
        if not isinstance(item, str):
            out.append(item)
            continue
        body, eol = _split_line_ending(item)
        if in_pem_block:
            footer = _PEM_FOOTER_RE.search(body)
            if footer is not None:
                in_pem_block = False
                tail = redact_sensitive_text(body[footer.end() :], runtime_secrets=runtime_secrets)
                out.append(f"[REDACTED_PRIVATE_KEY]{tail}{eol}")
            else:
                out.append(f"[REDACTED_PRIVATE_KEY]{eol}")
            continue
        header = _PEM_HEADER_RE.search(body)
        if header is not None and _PEM_FOOTER_RE.search(body[header.end() :]) is None:
            in_pem_block = True
            head = redact_sensitive_text(body[: header.start()], runtime_secrets=runtime_secrets)
            out.append(f"{head}[REDACTED_PRIVATE_KEY]{eol}")
            continue
        out.append(f"{redact_sensitive_text(body, runtime_secrets=runtime_secrets)}{eol}")
    return out


def redact_sensitive_logs(logs: Any, *, runtime_secrets: Sequence[str] = ()) -> Any:
    """Redact log lines while preserving container type, non-string items, and idempotency."""
    if logs is None:
        return None
    if isinstance(logs, str):
        return redact_sensitive_text(logs, runtime_secrets=runtime_secrets)
    if isinstance(logs, list):
        return _redact_log_sequence(logs, runtime_secrets=runtime_secrets)
    if isinstance(logs, tuple):
        return tuple(_redact_log_sequence(logs, runtime_secrets=runtime_secrets))
    return logs


def resolve_runs_log_path(log_path: str | Path | None = None) -> Path:
    """Resolve the active runs.jsonl destination (explicit arg > AES_RUNS_LOG > default)."""
    if log_path is not None:
        return Path(log_path)
    if env_path := os.environ.get(RUNS_LOG_ENV, "").strip():
        return Path(env_path)
    return DEFAULT_RUNS_LOG_PATH


def _resolve_git_head_path(repo_root: Path) -> Path | None:
    dot_git = repo_root / ".git"
    if dot_git.is_dir():
        head = dot_git / "HEAD"
        return head if head.is_file() else None
    if dot_git.is_file():
        try:
            first_line = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
        except (OSError, IndexError):
            return None
        if first_line.lower().startswith("gitdir:"):
            raw_dir = first_line.split(":", 1)[1].strip()
            if not raw_dir:
                return None
            git_dir = Path(raw_dir)
            if not git_dir.is_absolute():
                git_dir = (repo_root / git_dir).resolve()
            head = git_dir / "HEAD"
            return head if head.is_file() else None
    return None


def detect_git_branch(repo_root: Path = ROOT_DIR) -> str:
    """Read current git branch directly from .git/HEAD without spawning subprocesses."""
    global _BRANCH_CACHE
    try:
        head_path = _resolve_git_head_path(repo_root)
        if head_path is None:
            return "unknown"
        st = head_path.stat()
        key = str(head_path)
        with _BRANCH_LOCK:
            if _BRANCH_CACHE is not None and _BRANCH_CACHE[:3] == (key, st.st_mtime_ns, st.st_size):
                return _BRANCH_CACHE[3]
        raw = head_path.read_text(encoding="utf-8", errors="replace").strip()
        if raw.startswith("ref: refs/heads/"):
            branch = raw[len("ref: refs/heads/") :].strip() or "unknown"
        elif raw.startswith("ref: "):
            branch = raw[len("ref: ") :].strip() or "unknown"
        elif raw:
            branch = raw[:12]
        else:
            branch = "unknown"
        with _BRANCH_LOCK:
            _BRANCH_CACHE = (key, st.st_mtime_ns, st.st_size, branch)
        return branch
    except Exception:  # noqa: BLE001
        return "unknown"


def _clean_single_line(value: Any, *, max_len: int | None = None) -> str:
    text = redact_sensitive_text(str(value or ""))
    compact = re.sub(r"[\r\n\t]+", " ", text).strip()
    if max_len is not None and len(compact) > max_len:
        return compact[: max_len - 3] + "..."
    return compact


def _clean_optional_field(value: Any, *, max_len: int = 128) -> str | None:
    if value is None:
        return None
    cleaned = _clean_single_line(value, max_len=max_len)
    return cleaned or None


def _coerce_duration_ms(duration_ms: float) -> int:
    try:
        val = float(duration_ms)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(val) or val < 0:
        return 0
    return round(val)


def _coerce_exit_code(exit_code: int) -> int:
    try:
        return int(exit_code)
    except (TypeError, ValueError):
        return 1


def append_run_record(
    *,
    entry: str,
    action: str,
    duration_ms: float,
    exit_code: int = 0,
    status: str = "ok",
    error_code: str | None = None,
    fault_id: str | None = None,
    summary: str = "",
    branch: str | None = None,
    repo: str = REPO_NAME,
    log_path: str | Path | None = None,
    max_bytes: int = MAX_RUNS_LOG_BYTES,
) -> dict[str, Any] | None:
    """Append one redacted structured record to runs.jsonl (Fail-Safe, 5 MiB rotation)."""
    try:
        safe_exit = _coerce_exit_code(exit_code)
        record: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "ts": datetime.now(_CST).isoformat(timespec="milliseconds"),
            "repo": _clean_single_line(repo, max_len=64) or REPO_NAME,
            "entry": _clean_single_line(entry, max_len=64) or "unknown",
            "action": _clean_single_line(action, max_len=160) or "unknown",
            "branch": _clean_single_line(branch if branch is not None else detect_git_branch(), max_len=128) or "unknown",
            "duration_ms": _coerce_duration_ms(duration_ms),
            "exit_code": safe_exit,
            "status": _clean_single_line(status, max_len=32) or ("ok" if safe_exit == 0 else "error"),
            "error_code": _clean_optional_field(error_code),
            "fault_id": _clean_optional_field(fault_id),
            "summary": _clean_single_line(summary, max_len=_MAX_SUMMARY_CHARS),
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        target = resolve_runs_log_path(log_path)
        with _JOURNAL_LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            if max_bytes > 0 and target.is_file():
                try:
                    if target.stat().st_size >= max_bytes:
                        rotated = target.with_name(f"{target.name}.1")
                        os.replace(target, rotated)
                except OSError:
                    pass
            with target.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(line)
        return record
    except Exception:  # noqa: BLE001
        return None


def record_alas_task_run(
    *,
    config_name: str,
    task: str,
    command: str,
    duration_ms: float,
    success: bool,
    deferred: bool = False,
    error: BaseException | None = None,
    fault_id: str | None = None,
) -> dict[str, Any] | None:
    """Record a single AzurLaneAutoScript.run() completion/failure into runs.jsonl."""
    if deferred:
        status, exit_code, error_code = "deferred", 0, None
        detail = f": {error}" if error is not None and str(error) else ""
        summary = f"config={config_name} command={command} deferred{detail}"
    elif success:
        status, exit_code, error_code = "ok", 0, None
        summary = f"config={config_name} command={command} ok"
    elif error is not None:
        status, exit_code, error_code = "error", 1, type(error).__name__
        detail = f": {error}" if str(error) else ""
        summary = f"config={config_name} command={command} {error_code}{detail}"
    else:
        status, exit_code, error_code = "failed", 1, "TaskFailed"
        summary = f"config={config_name} command={command} failed"
    return append_run_record(
        entry="alas.run",
        action=task or command,
        duration_ms=duration_ms,
        exit_code=exit_code,
        status=status,
        error_code=error_code,
        fault_id=fault_id,
        summary=summary,
    )
