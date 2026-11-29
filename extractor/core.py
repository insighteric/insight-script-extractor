"""유튜브 스크립트 추출기 — 화면과 무관한 핵심 로직.

가이드북(IA-2026-GUIDE-001 v1.6)의 yt-dlp 절차를 그대로 옮기되, 두 군데를 바꿨다.
- 자막을 srt 대신 json3 로 받는다. ffmpeg 가 필요 없고, 자동 자막의 롤업 중복이
  애초에 생기지 않는다(json3 는 한 줄이 한 이벤트).
- 날짜 범위를 줄 때 시작일보다 오래된 영상을 만나면 목록 훑기를 멈춘다.
  채널 /videos 는 최신순이라 그 뒤는 볼 필요가 없다.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "InsightScriptExtractor"
ARCHIVE_NAME = "받은목록.txt"
MERGED_NAME = "전체스크립트.txt"
TEXT_DIR = "텍스트"
CHUNK_DIR = "분석용_나눔"

SUB_EXTS = (".json3", ".srt", ".vtt")

# ---------------------------------------------------------------- 주소 정리

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def normalize_url(raw: str) -> str:
    """사용자가 넣은 채널/영상 주소를 yt-dlp 가 받는 형태로 정리한다.

    - "@채널이름" 또는 youtube.com/@채널이름 → .../@채널이름/videos
    - youtube.com/channel/UCxxxx, /c/이름, /user/이름 → 끝에 /videos
    - 영상(watch?v=, youtu.be, shorts), 재생목록 주소는 그대로
    """
    s = raw.strip().strip('"').strip("'")
    if not s:
        raise ValueError("주소를 입력하세요.")
    if s.startswith("@"):
        return f"https://www.youtube.com/{s.split('/')[0]}/videos"
    if _ID_RE.match(s):
        return f"https://www.youtube.com/watch?v={s}"
    if not re.match(r"^https?://", s):
        s = "https://" + s
    m = re.match(r"^https?://(?:www\.|m\.)?youtube\.com/(@[^/?#]+|channel/[^/?#]+|c/[^/?#]+|user/[^/?#]+)(/[^?#]*)?", s)
    if m:
        base, tail = m.group(1), (m.group(2) or "").strip("/")
        if tail in ("", "featured", "home"):
            tail = "videos"
        return f"https://www.youtube.com/{base}/{tail}"
    if re.match(r"^https?://(?:www\.|m\.)?(youtube\.com|youtu\.be)/", s):
        return s
    raise ValueError("유튜브 채널·영상·재생목록 주소가 아닙니다.")


def is_channel_tab(url: str) -> bool:
    return bool(re.search(r"youtube\.com/(@|channel/|c/|user/)[^/]+/(videos|shorts|streams)$", url))


# ---------------------------------------------------------------- 날짜

def parse_date(s: str) -> str | None:
    """'2025-02-24', '2025.2.24', '20250224' → '20250224'. 빈 값은 None."""
    s = (s or "").strip()
    if not s:
        return None
    digits = re.findall(r"\d+", s)
    if len(digits) == 1 and len(digits[0]) == 8:
        y, mo, d = digits[0][:4], digits[0][4:6], digits[0][6:]
    elif len(digits) == 3:
        y, mo, d = digits
    else:
        raise ValueError(f"날짜 형식을 알 수 없습니다: {s} (예: 2025-02-24)")
    y, mo, d = int(y), int(mo), int(d)
    if not (1 <= mo <= 12 and 1 <= d <= 31 and 2005 <= y <= 2100):
        raise ValueError(f"날짜가 올바르지 않습니다: {s}")
    return f"{y:04d}{mo:02d}{d:02d}"


# ---------------------------------------------------------------- 실행 옵션

LANG_PRESETS = {
    # "ko.*" 로 하면 자동 자막이 ko·ko-orig 두 벌씩 받아져 요청만 늘어난다
    "한국어": "ko",
    "한국어 + 영어": "ko,en",
    "있는 자막 전부": "all,-live_chat",
}


@dataclass
class Job:
    url: str
    out_dir: Path
    langs: str = LANG_PRESETS["한국어"]
    date_after: str | None = None   # YYYYMMDD
    date_before: str | None = None  # YYYYMMDD
    recent_n: int | None = None     # 최근 N개
    urls_file: Path | None = None   # 목록에서 고른 영상들
    gentle: bool = True             # 429 방지용 휴식


def build_download_args(job: Job) -> list[str]:
    args = [
        "--skip-download",
        "--write-sub", "--write-auto-sub",
        "--sub-langs", job.langs,
        "--sub-format", "json3",
        "--ignore-errors",
        "--no-overwrites",
        "--no-update",
        "--newline",
        "--windows-filenames",
        "--encoding", "utf-8",
        "--download-archive", str(job.out_dir / ARCHIVE_NAME),
        "--force-write-archive",  # --skip-download 에서는 이게 있어야 받은 목록이 기록된다
        "--extractor-args", "youtube:lang=ko",
        "-o", "%(upload_date)s-%(title).120B [%(id)s].%(ext)s",
        "-P", str(job.out_dir),
    ]
    if job.gentle:
        args += ["--sleep-requests", "1", "--sleep-interval", "3", "--max-sleep-interval", "6",
                 "--sleep-subtitles", "2"]
    if job.recent_n:
        args += ["--playlist-end", str(job.recent_n)]
    if job.date_after:
        if is_channel_tab(job.url) and not job.urls_file:
            # 최신순 목록이라 시작일보다 오래된 영상이 나오면 그 뒤는 볼 필요가 없다.
            # --dateafter 를 같이 주면 yt-dlp 가 먼저 '범위 밖'으로 거르고 중단 조건은 보지 않으므로 빼야 한다.
            args += ["--break-match-filters", f"upload_date>={job.date_after}"]
        else:
            args += ["--dateafter", job.date_after]
    if job.date_before:
        args += ["--datebefore", job.date_before]
    if job.urls_file:
        args += ["-a", str(job.urls_file)]
    else:
        args.append(job.url)
    return args


def build_list_args(url: str, with_dates: bool, limit: int | None) -> list[str]:
    sep = "\t"
    args = ["--no-update", "--encoding", "utf-8", "--ignore-errors",
            "--extractor-args", "youtube:lang=ko"]
    if with_dates:
        args += ["--skip-download", "--sleep-requests", "1",
                 "--print", f"%(upload_date)s{sep}%(id)s{sep}%(title)s"]
    else:
        args += ["--flat-playlist", "--print", f"NA{sep}%(id)s{sep}%(title)s"]
    if limit:
        args += ["--playlist-end", str(limit)]
    args.append(url)
    return args


def parse_list_line(line: str) -> dict | None:
    parts = line.rstrip("\r\n").split("\t", 2)
    if len(parts) != 3 or not _ID_RE.match(parts[1]):
        return None
    date = parts[0] if re.fullmatch(r"\d{8}", parts[0]) else ""
    return {"date": date, "id": parts[1], "title": parts[2]}


# ---------------------------------------------------------------- 진행 로그 해석

_ITEM_RE = re.compile(r"Downloading item (\d+) of (\d+)")


def decode_line(raw: bytes) -> str:
    """Windows 의 yt-dlp.exe 는 파이프에 시스템 코드페이지(CP949)로 쓴다. UTF-8 이 아니면 그쪽으로 읽는다."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        import locale
        return raw.decode(locale.getpreferredencoding(False) or "cp949", errors="replace")


def parse_progress(line: str) -> tuple[int, int] | None:
    m = _ITEM_RE.search(line)
    return (int(m.group(1)), int(m.group(2))) if m else None


def diagnose(line: str) -> str | None:
    """yt-dlp 로그 한 줄에서 사용자가 알아야 할 문제를 뽑아 쉬운 말로 바꾼다."""
    low = line.lower()
    if "429" in line or "too many requests" in low:
        return "유튜브가 잠시 요청을 막았습니다(429). 고장이 아니라 속도 제한입니다. 10~15분 뒤 같은 설정으로 다시 누르면 받은 것은 건너뛰고 이어받습니다."
    if "sign in to confirm" in low:
        return "유튜브가 봇 확인을 요구합니다. 잠시 뒤 다시 시도하세요(‘천천히 받기’를 켜 두세요)."
    if "private video" in low or "members-only" in low or "join this channel" in low:
        return "비공개·멤버십 영상은 건너뜁니다(정상)."
    if "age" in low and "restricted" in low or "confirm your age" in low:
        return "연령 제한 영상은 건너뜁니다(정상)."
    if "there are no subtitles" in low or "no subtitles" in low:
        return "자막이 없는 영상이 있습니다. 자막 언어를 ‘있는 자막 전부’로 바꾸면 받아질 수 있습니다."
    if "unable to download video data" in low or "http error 403" in low:
        return "유튜브 쪽 변경으로 받기가 막혔을 수 있습니다. [엔진 업데이트]를 눌러 보세요."
    return None


# ---------------------------------------------------------------- 자막 → 텍스트

@dataclass
class Line:
    ms: int
    text: str


_SOUND_TAG_RE = re.compile(r"\[(?:음악|박수|웃음|박수 소리|웃음 소리|music|applause|laughter)\]", re.I)


def _clean(t: str) -> str:
    t = re.sub(r"<[^>]+>", "", t)          # vtt 단어 타이밍 태그
    t = _SOUND_TAG_RE.sub("", t)           # [음악] 같은 효과음 표시
    t = t.replace("&nbsp;", " ").replace("​", "")
    return re.sub(r"[ \t]+", " ", t).strip()


def parse_json3(path: Path) -> list[Line]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out: list[Line] = []
    for ev in data.get("events", []):
        segs = ev.get("segs")
        if not segs:
            continue
        text = "".join(s.get("utf8", "") for s in segs)
        for part in text.split("\n"):
            part = _clean(part)
            if part:
                out.append(Line(int(ev.get("tStartMs", 0)), part))
    return _dedupe(out)


_TS_RE = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{3})\s*-->")


def parse_srt_vtt(path: Path) -> list[Line]:
    """가이드북 방식으로 받은 .srt/.vtt 도 정리한다(타임코드·번호 제거 + 롤업 중복 제거)."""
    out: list[Line] = []
    ms = 0
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _TS_RE.search(raw)
        if m:
            h, mi, s, f = map(int, m.groups())
            ms = ((h * 60 + mi) * 60 + s) * 1000 + f
            continue
        s = raw.strip()
        if not s or s.isdigit() or s == "WEBVTT" or s.startswith(("Kind:", "Language:", "NOTE", "STYLE")):
            continue
        s = _clean(s)
        if s:
            out.append(Line(ms, s))
    return _dedupe(out)


def _dedupe(lines: list[Line]) -> list[Line]:
    """앞 줄과 같은 줄은 버린다(자동 자막 롤업 구조). 앞 줄이 뒷 줄의 앞부분이면 긴 쪽만 남긴다."""
    out: list[Line] = []
    for ln in lines:
        if out:
            prev = out[-1].text
            if ln.text == prev:
                continue
            if ln.text.startswith(prev) and len(ln.text) > len(prev):
                out[-1] = Line(out[-1].ms, ln.text)
                continue
        out.append(ln)
    return out


def load_lines(path: Path) -> list[Line]:
    return parse_json3(path) if path.suffix == ".json3" else parse_srt_vtt(path)


def fmt_ts(ms: int) -> str:
    s = ms // 1000
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


# ---------------------------------------------------------------- 파일명 해석·병합

_NAME_RE = re.compile(r"^(?P<date>\d{8}|NA)-(?P<title>.*?)(?: \[(?P<id>[A-Za-z0-9_-]{11})\])?\.(?P<lang>[A-Za-z0-9_-]+)\.(?:json3|srt|vtt)$")


@dataclass
class Video:
    path: Path
    date: str = ""
    title: str = ""
    vid: str = ""
    lang: str = ""
    lines: list[Line] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.vid}" if self.vid else ""

    @property
    def date_dot(self) -> str:
        d = self.date
        return f"{d[:4]}-{d[4:6]}-{d[6:]}" if re.fullmatch(r"\d{8}", d) else "날짜 미상"

    @property
    def header_name(self) -> str:
        return self.path.name


def _lang_rank(lang: str) -> int:
    """한 영상에 자막이 여럿이면 사람이 단 한국어 > 자동 한국어 > 기타 순으로 하나만 쓴다."""
    if lang == "ko":
        return 0
    if lang.startswith("ko"):
        return 1
    if lang.startswith("en"):
        return 3
    return 2


def collect_videos(folder: Path) -> list[Video]:
    picked: dict[str, Video] = {}
    for p in sorted(folder.iterdir()):
        if not p.is_file() or p.suffix not in SUB_EXTS:
            continue
        m = _NAME_RE.match(p.name)
        if m:
            v = Video(p, m["date"] if m["date"] != "NA" else "", m["title"], m["id"] or "", m["lang"])
        else:
            v = Video(p, title=p.stem)
        key = v.vid or f"{v.date}-{v.title}"
        cur = picked.get(key)
        if cur is None or (_lang_rank(v.lang), p.suffix != ".json3") < (_lang_rank(cur.lang), cur.path.suffix != ".json3"):
            picked[key] = v
    videos = sorted(picked.values(), key=lambda v: (v.date or "99999999", v.title))
    for v in videos:
        v.lines = load_lines(v.path)
    return videos


_END_RE = re.compile(r"(?:다|요|죠|까|[.?!？！。])[\"'”’)\]]*$")


def video_text(v: Video, timecodes: bool) -> str:
    """타임코드를 넣으면 자막 한 줄씩, 빼면 문장 끝에서만 줄을 바꿔 문단처럼 잇는다."""
    if timecodes:
        return "\n".join(f"[{fmt_ts(l.ms)}] {l.text}" for l in v.lines)
    out: list[str] = []
    buf: list[str] = []
    for l in v.lines:
        buf.append(l.text)
        if _END_RE.search(l.text):
            out.append(" ".join(buf))
            buf = []
    if buf:
        out.append(" ".join(buf))
    return "\n".join(out)


def video_block(v: Video, timecodes: bool) -> str:
    """통합 분석기 프롬프트가 기대하는 「===== 파일명 =====」 머리를 붙인다."""
    meta = f"[날짜] {v.date_dot}  [제목] {v.title}"
    if v.url:
        meta += f"\n[주소] {v.url}"
    return f"===== {v.header_name} =====\n{meta}\n\n{video_text(v, timecodes)}\n"


@dataclass
class MergeResult:
    videos: int
    chars: int
    merged: Path
    chunks: list[Path]
    empty: list[str]


def merge_folder(folder: Path, timecodes: bool = False, chunk_size: int = 8) -> MergeResult:
    folder = Path(folder)
    videos = collect_videos(folder)
    empty = [v.path.name for v in videos if not v.lines]
    videos = [v for v in videos if v.lines]

    txt_dir = folder / TEXT_DIR
    txt_dir.mkdir(exist_ok=True)
    for v in videos:
        name = re.sub(r"\.(json3|srt|vtt)$", ".txt", v.path.name)
        (txt_dir / name).write_text(video_block(v, timecodes), encoding="utf-8-sig")

    blocks = [video_block(v, timecodes) for v in videos]
    merged = folder / MERGED_NAME
    merged.write_text("\n".join(blocks), encoding="utf-8-sig")

    chunk_dir = folder / CHUNK_DIR
    if chunk_dir.exists():
        shutil.rmtree(chunk_dir)
    chunks: list[Path] = []
    if len(videos) > chunk_size:
        chunk_dir.mkdir()
        total = (len(videos) + chunk_size - 1) // chunk_size
        for i in range(total):
            part = blocks[i * chunk_size:(i + 1) * chunk_size]
            p = chunk_dir / f"분석용_{i + 1:02d}_of_{total:02d}.txt"
            p.write_text("\n".join(part), encoding="utf-8-sig")
            chunks.append(p)
    return MergeResult(len(videos), sum(len(b) for b in blocks), merged, chunks, empty)


# ---------------------------------------------------------------- yt-dlp 엔진 위치

def app_data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def engine_filename() -> str:
    return {"win32": "yt-dlp.exe", "darwin": "yt-dlp_macos"}.get(sys.platform, "yt-dlp")


def engine_download_url() -> str:
    return f"https://github.com/yt-dlp/yt-dlp/releases/latest/download/{engine_filename()}"


def find_engine() -> Path | None:
    """프로그램 옆 → 프로그램 전용 폴더 → PATH 순으로 yt-dlp 를 찾는다."""
    here = Path(getattr(sys, "_MEIPASS", None) or Path(sys.argv[0]).resolve().parent)
    exe_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else here
    for d in (exe_dir, app_data_dir()):
        p = d / engine_filename()
        if p.is_file():
            return p
    w = shutil.which("yt-dlp")
    return Path(w) if w else None


CLOUD_HINTS = ("onedrive", "icloud", "mybox", "dropbox", "google drive", "googledrive", "네이버")


def cloud_folder_warning(folder: Path) -> str | None:
    low = str(folder).lower()
    if any(h in low for h in CLOUD_HINTS):
        return "클라우드 동기화 폴더는 파일 잠금·충돌이 생길 수 있습니다. 바탕화면 같은 일반 폴더를 권장합니다."
    return None
