"""Pure-stdlib sensitive log redaction and structured JSONL run journal.

Provides:
- ``redact_sensitive_text`` / ``redact_sensitive_logs`` for ``handle_sensitive_logs()``
  and run-journal sanitization without harming common game telemetry numbers.
- ``append_run_record`` / ``record_alas_task_run`` for Fail-Safe append-only
  ``log/runs.jsonl`` logging with cross-process file locking and 5 MiB rotation.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import math
import os
import re
import sys
import threading
import time
from collections.abc import Generator, Iterable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = "1.0.0"
FAULT_SCHEMA_VERSION = "1.0.0"
REPO_NAME = "AutoEpicSeven"
RUNS_LOG_ENV = "AES_RUNS_LOG"
DEFAULT_RUNS_LOG_PATH = ROOT_DIR / "log" / "runs.jsonl"
FAULTS_LOG_ENV = "AES_FAULTS_LOG"
DEFAULT_FAULTS_LOG_PATH = ROOT_DIR / "log" / "faults.jsonl"
MAX_RUNS_LOG_BYTES = 5 * 1024 * 1024
MAX_FAULTS_LOG_BYTES = 5 * 1024 * 1024
_MAX_SUMMARY_CHARS = 500
_LOCK_TIMEOUT_SEC = 2.0
_CST = timezone(timedelta(hours=8))

_JOURNAL_LOCK = threading.Lock()
_BRANCH_LOCK = threading.Lock()
_BRANCH_CACHE: tuple[str, int, int, str] | None = None
_UI_PAGE_LOCK = threading.Lock()
_LAST_UI_PAGE: str | None = None

# PEM private key markers built via concatenation to avoid static secret-scanner false positives.
_PEM_BEGIN = "-----" + "BEGIN "
_PEM_END = "-----" + "END "
_PEM_TAIL = "PRIVATE " + "KEY" + "-----"
_PEM_HEADER_RE = re.compile(re.escape(_PEM_BEGIN) + r"[A-Z0-9 ]{0,48}" + re.escape(_PEM_TAIL))
_PEM_FOOTER_RE = re.compile(re.escape(_PEM_END) + r"[A-Z0-9 ]{0,48}" + re.escape(_PEM_TAIL))

# URL credentials in authority segment only (bounded scheme + lookbehind prevents O(N^2) backtracking).
_URL_USERINFO_RE = re.compile(
    r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]{0,15}://)(?!\[REDACTED\]@)([^/\s?#\"']+)@"
)

# Explicit UID (Chinese & English keys, quoted/unquoted, parenthesized, inline up to 20 digits).
_UID_PAREN_RE = re.compile(
    r"(?i)"
    r"((?:(?:玩家|角色|账号|账户|用户|游戏)(?:U[I1l|]D|ID|编号)"
    r"|(?<![A-Za-z0-9_])U[I1l|]D)[ \t]*[(（][ \t]*)"
    r"(?!\[UID_REDACTED\]|\[REDACTED)"
    r"([A-Za-z0-9][A-Za-z0-9_.-]{3,63})"
    r"([ \t]*[)）])"
)
_UID_KV_RE = re.compile(
    r"(?i)"
    r"((?:[\"']?)"
    r"(?:(?:玩家|角色|账号|账户|用户|游戏)(?:U[I1l|]D|ID|编号)"
    r"|(?<![A-Za-z0-9_])(?:U[I1l|]D|(?:user|account|player|role)[_-]?(?:id|uid))(?![A-Za-z0-9_]))"
    r"(?:[\"']?)[ \t]*[:=：#][ \t]*)"
    r"(?![\"']?(?:\[UID_REDACTED\]|\[REDACTED|<REDACTED|(?:null|none|true|false)(?![A-Za-z0-9_.-])))"
    r"(\"(?:\\.|[^\"\\]){2,128}\"|'(?:\\.|[^'\\]){2,128}'|[A-Za-z0-9][A-Za-z0-9_.-]{3,63})"
)
_UID_INLINE_RE = re.compile(
    r"(?i)"
    r"((?:玩家|角色|账号|账户|用户|游戏)(?:U[I1l|]D|ID|编号)[ \t]+"
    r"|(?<![A-Za-z0-9_])U[I1l|]D(?:[ \t]*[:：#=\-][ \t]*|[ \t]+)?)"
    r"(?!\[UID_REDACTED\]|\[REDACTED)"
    r"\d(?:[-]?\d){4,19}(?!\d)"
)

# Chinese mainland mobile numbers (+86 / 86 / 0086, consistent separator, no cross-newline match).
_CN_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?P<cc>(?:\+?86|0086)[ \t\-]?)?(1[3-9]\d)(?P<sep>[ \t\-]?)(\d{4})(?P=sep)(\d{4})(?![A-Za-z0-9])"
)
_GAME_NUMERIC_KEY_PREFIX_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:gold|coins?|silver|damage|dmg|hp|cp|exp|score|power|"
    r"skystone|stamina|leif|bookmark|mystic|covenant|conquest_points|stigma|powder|"
    r"ts|ms|timestamp|duration_ms|elapsed_ms|bytes|size|offset|count|total)[ \t]*[:=：][ \t]*$"
)

# Email addresses.
_EMAIL_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9._%+-])"
)

# Host user home paths (Windows / macOS / Linux / /root/), Unicode & bounded spaces, stop at CJK punct.
_PATH_CHAR = r"[^\s\"'<>|(),;\]}，。；：！？、“”‘’（）【】]"
_WIN_USER_CHAR = r"[^\s:\\/\"'<>|(),;\]}，。；：！？、“”‘’（）【】]"
_POSIX_USER_CHAR = r"[^\s:/\"'<>|(),;\]}，。；：！？、“”‘’（）【】]"
_WIN_USER_PATH_RE = re.compile(
    rf"[A-Za-z]:(?:[\\/]+)Users(?:[\\/]+)"
    rf"(?!(?:<|example(?=[\\/]|$|\s)|placeholder(?=[\\/]|$|\s)))"
    rf"(?:{_WIN_USER_CHAR}+(?:[ ]{_WIN_USER_CHAR}+){{1,2}}(?=[\\/])|{_WIN_USER_CHAR}+)"
    rf"(?:[\\/]{_PATH_CHAR}+)*",
    re.IGNORECASE,
)
_POSIX_USER_PATH_RE = re.compile(
    rf"(?<![A-Za-z0-9_])(?:"
    rf"/(?:Users|home)/(?!(?:<|example(?=/|$|\s)|placeholder(?=/|$|\s)))"
    rf"(?:{_POSIX_USER_CHAR}+(?:[ ]{_POSIX_USER_CHAR}+){{1,2}}(?=/)|{_POSIX_USER_CHAR}+)"
    rf"(?:/{_PATH_CHAR}+)*"
    rf"|/root(?:/{_PATH_CHAR}*|(?=$|[\s\"'<>|(),;\]}}，。；：！？、“”‘’（）【】]))"
    rf")"
)

# Auth tokens, JWTs, known API key prefixes, Cookie headers, and sensitive KV pairs.
_HSPACE = r"[^\S\r\n]"
_BEARER_TOKEN_RE = re.compile(
    r"(?i)\b(Bearer" + _HSPACE + r"+)(?!\[REDACTED(?:_TOKEN)?\])[A-Za-z0-9._~+/=-]{6,}"
)
_BASIC_AUTH_RE = re.compile(
    r"(?i)\b(Basic" + _HSPACE + r"+)(?!\[REDACTED(?:_TOKEN)?\])[A-Za-z0-9+/=]{8,}"
)
_DIGEST_AUTH_RE = re.compile(
    r"(?i)(\bAuthorization[\"']?" + _HSPACE + r"*[:=：]" + _HSPACE + r"*Digest" + _HSPACE
    + r"+)(?!\[REDACTED(?:_TOKEN)?\])[^\s}\]][^\r\n}\]]*"
)
_AUTH_QUOTED_VALUE = r"\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'"
_AUTH_OBJECT_ATOM = r"(?:[^{}\"'\r\n]|" + _AUTH_QUOTED_VALUE + r")"
_AUTH_OBJECT_L1 = _AUTH_OBJECT_ATOM + r"*"
_AUTH_OBJECT_L2 = r"(?:" + _AUTH_OBJECT_ATOM + r"|\{" + _AUTH_OBJECT_L1 + r"\})*"
_AUTH_OBJECT_L3 = r"(?:" + _AUTH_OBJECT_ATOM + r"|\{" + _AUTH_OBJECT_L2 + r"\})*"
_AUTH_OBJECT_VALUE = r"\{" + _AUTH_OBJECT_L3 + r"\}"
_AUTHORIZATION_HEADER_RE = re.compile(
    r"(?i)"
    r"((?:[\"']?)(?<![A-Za-z0-9_-])authorization(?:[\"']?)"
    + _HSPACE + r"*[:=：]" + _HSPACE + r"*)"
    r"(?!" + _HSPACE + r"*[\"']?" + _HSPACE + r"*(?:"
    r"\[REDACTED(?:_TOKEN|_SECRET)?\]"
    r"|(?:Bearer|Basic|Digest)" + _HSPACE + r"+\[REDACTED(?:_TOKEN)?\]"
    r"|(?:null|none|true|false)(?![A-Za-z0-9_.-])"
    r")" + _HSPACE + r"*(?:$|[\r\n\"',;}\]]))"
    r"(" + _AUTH_QUOTED_VALUE + r"|" + _AUTH_OBJECT_VALUE + r"|[^\r\n}]+)"
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b")
_API_SECRET_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{12,}|"
    r"glpat-[A-Za-z0-9_-]{16,}|"
    r"sk-[A-Za-z0-9_\-]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"AIza[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{16}|"
    r"LTAI[A-Za-z0-9]{12,}|AKID[A-Za-z0-9]{16,})\b"
)
_COOKIE_KV_RE = re.compile(
    r"(?i)"
    r"((?:[\"']?)(?<![A-Za-z0-9_-])(?:[A-Za-z0-9_-]*cookies?(?:[_-]?headers?)?|set[_-]?cookies?)(?![A-Za-z0-9_])(?:[\"']?)[ \t]*[:=：][ \t]*)"
    r"(?![\"']?(?:\[REDACTED|<REDACTED|(?:null|none|true|false)(?![A-Za-z0-9_.-])))"
    r"(\"(?:\\.|[^\"\\])+\"|'(?:\\.|[^'\\])+'|[^\s}\]][^\r\n}\]]*)"
)
_KV_SECRET_RE = re.compile(
    r"(?i)"
    r"((?:[\"']?)"
    r"(?:(?:用户名|密码|口令|密钥|秘钥|令牌|凭据|凭证|账号列表|账号|账户|手机号|电话号码|邮箱)"
    r"|(?<![A-Za-z0-9_-])[A-Za-z0-9_-]*"
    r"(?:token|api[_-]?key|secret|password|passwd|credential|session[_-]?id|"
    r"authorization|user[_-]?name|open[_-]?id|stove[_-]?id)(?![A-Za-z0-9_]))"
    r"(?:[\"']?)[ \t]*[:=：][ \t]*)"
    r"(?![\"']?(?:(?:Bearer|Basic|Digest)[ \t]+\[REDACTED(?:_TOKEN)?\]|\[REDACTED|\[UID_REDACTED\]|\[PHONE_REDACTED\]|\[EMAIL_REDACTED\]"
    r"|<REDACTED|<USER_PATH>|(?:null|none|true|false)(?![A-Za-z0-9_.-])))"
    r"(\"(?:\\.|[^\"\\])+\"|'(?:\\.|[^'\\])+'|[^\s,;\}\]，。；]+)"
)

# Private IPv4 (plus link-local / CGNAT) and non-loopback IPv6 (including IPv4-mapped IPv6).
_IPV4_DOTTED = r"\d{1,3}(?:\.\d{1,3}){3}"
_IPV4_RE = re.compile(rf"(?<!\d)(?<!\d\.)({_IPV4_DOTTED})(?::\d{{1,5}})?(?!\.\d)(?!\d)")
_BRACKET_IPV6_RE = re.compile(
    rf"\[([0-9a-fA-F:]+(?::{_IPV4_DOTTED})?(?:%[A-Za-z0-9._-]+)?)\](?::\d{{1,5}})?"
)
_BARE_IPV6_RE = re.compile(
    rf"(?<![A-Za-z0-9:])("
    rf"[0-9a-fA-F]{{0,4}}(?::[0-9a-fA-F]{{0,4}}){{2,6}}:{_IPV4_DOTTED}(?:%[A-Za-z0-9._-]+)?"
    rf"|[0-9a-fA-F]{{0,4}}(?::[0-9a-fA-F]{{0,4}}){{2,7}}(?:%[A-Za-z0-9._-]+)?"
    rf")(?![A-Za-z0-9:]|\.\d)"
)
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")


def _replace_kv_value(match: re.Match[str], placeholder: str) -> str:
    prefix, val = match.group(1), match.group(2)
    if val.startswith('"') and val.endswith('"'):
        return f'{prefix}"{placeholder}"'
    if val.startswith("'") and val.endswith("'"):
        return f"{prefix}'{placeholder}'"
    return f"{prefix}{placeholder}"


def _redact_authorization_header(match: re.Match[str]) -> str:
    """Redact an Authorization value while preserving valid JSON object shape."""
    prefix, val = match.group(1), match.group(2)
    if prefix.lstrip()[:1] in ('"', "'") and not val.startswith(('"', "'")):
        return f'{prefix}"[REDACTED_TOKEN]"'
    return _replace_kv_value(match, "[REDACTED_TOKEN]")


def _redact_cn_phone(match: re.Match[str]) -> str:
    if not match.group("cc") and not match.group("sep"):
        before = match.string[max(0, match.start() - 32) : match.start()]
        if _GAME_NUMERIC_KEY_PREFIX_RE.search(before):
            return match.group(0)
    return "[PHONE_REDACTED]"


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
    if parsed.ipv4_mapped is not None:
        return not (parsed.ipv4_mapped.is_loopback or parsed.ipv4_mapped.is_unspecified)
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


def _scan_pem_linear(
    text: str,
    *,
    in_pem_block: bool = False,
    close_unclosed_at_eof: bool = True,
) -> tuple[str, bool]:
    """O(N) linear scanner for PEM private key blocks (handles unclosed and multi-block lines)."""
    if not in_pem_block and _PEM_BEGIN not in text:
        return text, False
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        if in_pem_block:
            footer = _PEM_FOOTER_RE.search(text, pos)
            if footer is None:
                out.append("[REDACTED_PRIVATE_KEY]")
                return "".join(out), (not close_unclosed_at_eof)
            out.append("[REDACTED_PRIVATE_KEY]")
            pos = footer.end()
            in_pem_block = False
        else:
            header = _PEM_HEADER_RE.search(text, pos)
            if header is None:
                out.append(text[pos:])
                break
            if header.start() > pos:
                out.append(text[pos : header.start()])
            pos = header.end()
            footer = _PEM_FOOTER_RE.search(text, pos)
            if footer is None:
                out.append("[REDACTED_PRIVATE_KEY]")
                return "".join(out), (not close_unclosed_at_eof)
            out.append("[REDACTED_PRIVATE_KEY]")
            pos = footer.end()
            in_pem_block = False
    return "".join(out), in_pem_block


def _redact_non_pem_text(text: str, *, runtime_secrets: Sequence[str] = ()) -> str:
    s = text
    for secret in runtime_secrets:
        tok = str(secret or "").strip()
        if len(tok) >= 4 and tok in s:
            s = s.replace(tok, "[REDACTED]")
    if "://" in s:
        s = _URL_USERINFO_RE.sub(r"\1[REDACTED]@", s)
    s = _UID_PAREN_RE.sub(r"\1[UID_REDACTED]\3", s)
    s = _UID_KV_RE.sub(lambda m: _replace_kv_value(m, "[UID_REDACTED]"), s)
    s = _UID_INLINE_RE.sub(r"\1[UID_REDACTED]", s)
    s = _CN_PHONE_RE.sub(_redact_cn_phone, s)
    s = _EMAIL_RE.sub("[EMAIL_REDACTED]", s)
    s = _WIN_USER_PATH_RE.sub("<USER_PATH>", s)
    s = _POSIX_USER_PATH_RE.sub("<USER_PATH>", s)
    s = _BEARER_TOKEN_RE.sub(r"\1[REDACTED_TOKEN]", s)
    s = _BASIC_AUTH_RE.sub(r"\1[REDACTED_TOKEN]", s)
    s = _DIGEST_AUTH_RE.sub(r"\1[REDACTED_TOKEN]", s)
    s = _AUTHORIZATION_HEADER_RE.sub(_redact_authorization_header, s)
    s = _JWT_RE.sub("[REDACTED_TOKEN]", s)
    s = _API_SECRET_RE.sub("[REDACTED_SECRET]", s)
    s = _COOKIE_KV_RE.sub(lambda m: _replace_kv_value(m, "[REDACTED]"), s)
    s = _KV_SECRET_RE.sub(lambda m: _replace_kv_value(m, "[REDACTED]"), s)
    s = _BRACKET_IPV6_RE.sub(_redact_ipv6, s)
    s = _BARE_IPV6_RE.sub(_redact_ipv6, s)
    s = _IPV4_RE.sub(_redact_ipv4, s)
    return s


def redact_sensitive_text(text: str, *, runtime_secrets: Sequence[str] = ()) -> str:
    """Redact UIDs, CN phones, emails, user paths, credentials, PEM keys, and private IPs."""
    if not text:
        return ""
    s, _ = _scan_pem_linear(str(text), in_pem_block=False, close_unclosed_at_eof=True)
    return _redact_non_pem_text(s, runtime_secrets=runtime_secrets)


def _redact_log_sequence(items: Iterable[Any], *, runtime_secrets: Sequence[str] = ()) -> list[Any]:
    out: list[Any] = []
    in_pem_block = False
    for item in items:
        if not isinstance(item, str):
            out.append(item)
            continue
        body, eol = _split_line_ending(item)
        pem_cleaned, in_pem_block = _scan_pem_linear(
            body,
            in_pem_block=in_pem_block,
            close_unclosed_at_eof=False,
        )
        redacted = _redact_non_pem_text(pem_cleaned, runtime_secrets=runtime_secrets)
        out.append(f"{redacted}{eol}")
    return out


def redact_sensitive_logs(logs: Any, *, runtime_secrets: Sequence[str] = ()) -> Any:
    """Redact log lines while preserving container type, non-string items, and idempotency."""
    if logs is None or isinstance(logs, (bytes, bytearray)):
        return logs
    if isinstance(logs, str):
        return redact_sensitive_text(logs, runtime_secrets=runtime_secrets)
    if isinstance(logs, list):
        return _redact_log_sequence(logs, runtime_secrets=runtime_secrets)
    if isinstance(logs, tuple):
        return tuple(_redact_log_sequence(logs, runtime_secrets=runtime_secrets))
    if isinstance(logs, set):
        return {
            redact_sensitive_text(item, runtime_secrets=runtime_secrets) if isinstance(item, str) else item
            for item in logs
        }
    if isinstance(logs, frozenset):
        return frozenset(
            redact_sensitive_text(item, runtime_secrets=runtime_secrets) if isinstance(item, str) else item
            for item in logs
        )
    if isinstance(logs, dict):
        return {
            (redact_sensitive_text(k, runtime_secrets=runtime_secrets) if isinstance(k, str) else k): (
                redact_sensitive_logs(v, runtime_secrets=runtime_secrets)
            )
            for k, v in logs.items()
        }
    if isinstance(logs, Iterable):
        return _redact_log_sequence(logs, runtime_secrets=runtime_secrets)
    return logs


def resolve_runs_log_path(log_path: str | Path | None = None) -> Path:
    """Resolve the active runs.jsonl destination (explicit arg > AES_RUNS_LOG > default)."""
    if log_path is not None:
        return Path(log_path)
    if env_path := os.environ.get(RUNS_LOG_ENV, "").strip():
        return Path(env_path)
    return DEFAULT_RUNS_LOG_PATH


def resolve_faults_log_path(log_path: str | Path | None = None) -> Path:
    """Resolve faults.jsonl (explicit > AES_FAULTS_LOG > sibling of AES_RUNS_LOG > default)."""
    if log_path is not None:
        return Path(log_path)
    if env_path := os.environ.get(FAULTS_LOG_ENV, "").strip():
        return Path(env_path)
    if runs_path := os.environ.get(RUNS_LOG_ENV, "").strip():
        return Path(runs_path).with_name("faults.jsonl")
    return DEFAULT_FAULTS_LOG_PATH


def record_current_ui_page(page_name: str | None) -> None:
    """Remember the last recognized UI page for structured fault diagnostics."""
    global _LAST_UI_PAGE
    cleaned = _clean_single_line(page_name, max_len=64) if page_name else None
    with _UI_PAGE_LOCK:
        _LAST_UI_PAGE = cleaned or None


def get_current_ui_page() -> str | None:
    """Return the last recognized UI page name, if any."""
    with _UI_PAGE_LOCK:
        return _LAST_UI_PAGE


@contextlib.contextmanager
def _cross_process_file_lock(lock_path: Path, *, timeout_sec: float = _LOCK_TIMEOUT_SEC) -> Generator[None, None, None]:
    """Acquire a bounded cross-process lock on a sibling .lock file (Windows msvcrt / POSIX fcntl)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as fh:
        fd = fh.fileno()
        locked = False
        deadline = time.perf_counter() + max(0.0, timeout_sec)
        try:
            if sys.platform == "win32":
                import msvcrt

                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.perf_counter() >= deadline:
                            raise
                        time.sleep(0.005)
            else:
                import fcntl

                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except OSError:
                        if time.perf_counter() >= deadline:
                            raise
                        time.sleep(0.005)
            yield
        finally:
            if locked:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass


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
    """Append one redacted structured record to runs.jsonl (Fail-Safe, cross-process locked, 5 MiB rotation)."""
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
        lock_path = target.with_name(f"{target.name}.lock")
        with _JOURNAL_LOCK, _cross_process_file_lock(lock_path):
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
                fh.flush()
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


_FAULT_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:^|_)(?:"
    r"uids?|user[_-]?ids?|account[_-]?ids?|player[_-]?ids?|role[_-]?ids?|"
    r"phones?|mobiles?|tel|emails?|mails?|paths?|files?|dirs?|tokens?|secrets?|passwords?|passwd|"
    r"credentials?|cookies?|authorization|sessions?|api[_-]?keys?|open[_-]?ids?|stove[_-]?ids?|"
    r"user[_-]?names?|usernames?"
    r")(?=_|$)"
)
_FAULT_SENSITIVE_CJK_TOKENS = (
    "玩家uid", "角色uid", "账号id", "账户id", "用户id", "游戏id", "用户名",
    "密码", "口令", "密钥", "秘钥", "令牌", "凭据", "凭证", "账号", "账户",
    "手机号", "电话号码", "邮箱",
)
_FAULT_SENSITIVE_COMPACT_ROOTS = (
    "userid", "accountid", "playerid", "roleid", "emailaddress",
    "useremail", "mobilephone",
    "password", "passwd", "credential", "authorization",
    "apikey", "openid", "stoveid", "username",
    "accesstoken", "refreshtoken", "phonenumber", "filepath", "homedir",
    "sessionid", "setcookies", "cookieheader", "cookiesheader",
)
_SAFE_NUMERIC_KEY_RE = re.compile(
    r"(?i)^(?:gold|coins?|silver|damage|dmg|hp|cp|exp|score|power|skystone|"
    r"stamina|leif|bookmark|mystic|covenant|conquest_points|stigma|powder|"
    r"ts|ms|timestamp|duration_ms|elapsed_ms|bytes|size|offset|count|total|"
    r"clicks?|stages?|level)$"
)
_CN_INT_PHONE_MIN = 13_000_000_000
_CN_INT_PHONE_MAX = 19_999_999_999
_PHONE_REDACTED = "[PHONE_REDACTED]"
_FAULT_ABS_HOST_PATH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9+.:_-])"
    r"(?:[A-Za-z]:[\\/][^\s\"'<>|(),;\]}]+"
    r"|/(?:var|opt|etc|srv|usr|tmp|mnt|data|app|workspace|run|proc|sys|bin|lib|device|private)"
    r"(?:/[^\s\"'<>|(),;\]}]*)?)"
)


def _sanitize_fault_text(value: Any, *, max_len: int = 300) -> str:
    cleaned = _clean_single_line(value, max_len=max_len)
    return _FAULT_ABS_HOST_PATH_RE.sub("<HOST_PATH>", cleaned)


def _normalize_fault_key(key: Any) -> str:
    text = str(key or "")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "_", text).strip("_").lower()


def _is_fault_sensitive_key(key: Any) -> bool:
    normalized = _normalize_fault_key(key)
    if not normalized:
        return False
    lowered = str(key or "").lower()
    if any(token in lowered for token in _FAULT_SENSITIVE_CJK_TOKENS):
        return True
    if any(root in normalized.replace("_", "") for root in _FAULT_SENSITIVE_COMPACT_ROOTS):
        return True
    return bool(_FAULT_SENSITIVE_KEY_RE.search(normalized))


def _is_safe_numeric_key(key: Any) -> bool:
    return bool(_SAFE_NUMERIC_KEY_RE.fullmatch(_normalize_fault_key(key)))


def _sanitize_fault_value(value: Any, *, depth: int = 0, key: str = "") -> Any:
    if key and _is_fault_sensitive_key(key):
        if value is None:
            return None
        return "[REDACTED]"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and not _is_safe_numeric_key(key)
            and _CN_INT_PHONE_MIN <= value <= _CN_INT_PHONE_MAX
        ):
            return _PHONE_REDACTED
        return value
    if depth >= 4:
        return _sanitize_fault_text(value, max_len=120)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (item_key, item) in enumerate(value.items()):
            if index >= 24:
                break
            safe_key = _clean_single_line(item_key, max_len=64) or f"field_{index}"
            out[safe_key] = _sanitize_fault_value(
                item, depth=depth + 1, key=str(item_key)
            )
        return out
    if isinstance(value, (list, tuple)):
        return [
            _sanitize_fault_value(item, depth=depth + 1, key=key)
            for item in list(value)[:20]
        ]
    return _sanitize_fault_text(value, max_len=300)


def _sanitize_fault_path(value: Any) -> str | None:
    if value is None:
        return None
    raw = str(value).strip().replace("\\", "/")
    is_absolute = bool(re.match(r"^(?:[A-Za-z]:/|//|/)", raw))
    if is_absolute:
        try:
            candidate = Path(raw)
            raw = candidate.resolve().relative_to(ROOT_DIR.resolve()).as_posix()
        except (OSError, ValueError):
            return "<HOST_PATH>"
    try:
        if Path(raw).is_absolute():
            raw = Path(raw).resolve().relative_to(ROOT_DIR.resolve()).as_posix()
    except (OSError, ValueError):
        return "<HOST_PATH>"
    while raw.startswith("./"):
        raw = raw[2:]
    raw = re.sub(r"/{2,}", "/", raw)
    return _sanitize_fault_text(raw, max_len=240) or None


def compute_fault_fingerprint(
    *,
    task: str,
    error_code: str,
    summary: str,
    page_state: dict[str, Any] | None = None,
    task_state: dict[str, Any] | None = None,
) -> str:
    """Build a stable dedupe fingerprint from redacted fault identity fields."""
    safe_task = _sanitize_fault_text(task, max_len=64).lower()
    safe_code = _sanitize_fault_text(error_code, max_len=64).lower()
    safe_summary = _sanitize_fault_text(summary, max_len=_MAX_SUMMARY_CHARS).lower()
    page = (page_state or {}).get("page", "")
    reason = (task_state or {}).get("reason", "")
    material = "|".join(
        (
            safe_task,
            safe_code,
            re.sub(r"\s+", " ", safe_summary).strip(),
            _sanitize_fault_text(page, max_len=64).lower(),
            _sanitize_fault_text(reason, max_len=128).lower(),
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def record_fault(
    *,
    task: str,
    error_code: str,
    summary: str,
    page_state: dict[str, Any] | None = None,
    task_state: dict[str, Any] | None = None,
    snapshot_dir: str | Path | None = None,
    log_file: str | Path | None = None,
    repro: str | None = None,
    log_path: str | Path | None = None,
    max_bytes: int = MAX_FAULTS_LOG_BYTES,
) -> dict[str, Any] | None:
    """Upsert one redacted fault into log/faults.jsonl and aggregate by fingerprint."""
    try:
        safe_task = _sanitize_fault_text(task, max_len=64) or "unknown"
        safe_code = _sanitize_fault_text(error_code, max_len=64) or "UnknownError"
        safe_summary = _sanitize_fault_text(summary, max_len=_MAX_SUMMARY_CHARS) or safe_code
        safe_page_state = _sanitize_fault_value(page_state or {}, depth=0)
        if not isinstance(safe_page_state, dict):
            safe_page_state = {}
        safe_task_state = _sanitize_fault_value(task_state or {}, depth=0)
        if not isinstance(safe_task_state, dict):
            safe_task_state = {}
        fingerprint = compute_fault_fingerprint(
            task=safe_task,
            error_code=safe_code,
            summary=safe_summary,
            page_state=safe_page_state,
            task_state=safe_task_state,
        )
        fault_id = f"fault-{fingerprint}"
        now = datetime.now(_CST).isoformat(timespec="milliseconds")
        safe_snapshot = _sanitize_fault_path(snapshot_dir)
        safe_log_file = _sanitize_fault_path(log_file)
        safe_repro = _sanitize_fault_text(repro, max_len=240) or None

        target = resolve_faults_log_path(log_path)
        lock_path = target.with_name(f"{target.name}.lock")
        with _JOURNAL_LOCK, _cross_process_file_lock(lock_path):
            target.parent.mkdir(parents=True, exist_ok=True)
            records: list[dict[str, Any]] = []
            if target.is_file():
                try:
                    raw_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    raw_lines = []
                for raw_line in raw_lines:
                    raw_line = raw_line.strip()
                    if not raw_line:
                        continue
                    try:
                        parsed = json.loads(raw_line)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(parsed, dict):
                        records.append(parsed)

            existing = next(
                (index for index, item in enumerate(records)
                 if item.get("fingerprint") == fingerprint),
                None,
            )
            if existing is None:
                record: dict[str, Any] = {
                    "schema_version": FAULT_SCHEMA_VERSION,
                    "fault_id": fault_id,
                    "fingerprint": fingerprint,
                    "status": "open",
                    "ts": now,
                    "first_seen": now,
                    "last_seen": now,
                    "occurrences": 1,
                    "task": safe_task,
                    "error_code": safe_code,
                    "summary": safe_summary,
                    "page_state": safe_page_state,
                    "task_state": safe_task_state,
                    "snapshot_dir": safe_snapshot,
                    "log_file": safe_log_file,
                    "repro": safe_repro,
                }
                if max_bytes > 0 and target.is_file():
                    try:
                        if target.stat().st_size >= max_bytes:
                            os.replace(target, target.with_name(f"{target.name}.1"))
                            records = []
                    except OSError:
                        pass
                records.append(record)
            else:
                record = records[existing]
                try:
                    count = int(record.get("occurrences", 1))
                except (TypeError, ValueError, OverflowError):
                    count = 1
                record["occurrences"] = max(1, count) + 1
                record["last_seen"] = now
                record["ts"] = now
                record["summary"] = safe_summary
                status = str(record.get("status", "") or "").strip().lower()
                if status == "resolved":
                    resolved_fields = {}
                    for field in (
                        "resolved_at",
                        "resolution_commit",
                        "resolution_summary",
                    ):
                        if field in record:
                            resolved_fields[field] = record.pop(field)
                    if resolved_fields:
                        history = record.get("resolution_history")
                        if not isinstance(history, list):
                            history = []
                        history.append(resolved_fields)
                        record["resolution_history"] = history[-10:]
                    record["status"] = "open"
                    record["reopened_at"] = now
                elif not status:
                    record["status"] = "open"
                if safe_page_state:
                    record["page_state"] = safe_page_state
                if safe_task_state:
                    record["task_state"] = safe_task_state
                if safe_snapshot:
                    record["snapshot_dir"] = safe_snapshot
                if safe_log_file:
                    record["log_file"] = safe_log_file
                if safe_repro:
                    record["repro"] = safe_repro

            payload = "".join(
                json.dumps(item, ensure_ascii=False) + "\n" for item in records
            )
            temp_path = target.with_name(f"{target.name}.tmp-{os.getpid()}")
            try:
                temp_path.write_text(payload, encoding="utf-8", newline="\n")
                os.replace(temp_path, target)
            except Exception:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            return record
    except Exception:  # noqa: BLE001
        return None
