"""인사이트 스크립트 추출기 — 유튜브 채널 자막을 텍스트로 일괄 추출하는 데스크톱 프로그램."""

from __future__ import annotations

import os
import queue
import stat
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from extractor import core
from extractor.prompts import ANALYZER_PROMPT

VERSION = "1.0.0"
TITLE = "인사이트 스크립트 추출기"
GOLD = "#C9A24B"
INK = "#111111"
FONT = "Malgun Gothic" if sys.platform == "win32" else "Apple SD Gothic Neo"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def default_out_dir() -> Path:
    desk = Path.home() / "Desktop"
    return (desk if desk.exists() else Path.home()) / "youtube_scripts"


def open_path(p: Path) -> None:
    if sys.platform == "win32":
        os.startfile(p)  # noqa: S606 - 사용자 폴더 열기
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"{TITLE}  v{VERSION}")
        # 글꼴(pt)은 화면 배율을 따라 커지지만 창 크기(px)는 그대로라, 배율만큼 키워야 아래 로그가 잘리지 않는다
        k = max(1.0, self.winfo_fpixels("1i") / 96)
        w, h = int(880 * k), int(820 * k)
        h = min(h, int(self.winfo_screenheight() * 0.9))
        self.geometry(f"{w}x{h}")
        self.minsize(int(760 * k), int(600 * k))
        self.q: queue.Queue = queue.Queue()
        self.proc: subprocess.Popen | None = None
        self.stopping = False
        self.list_items: list[dict] = []
        self._style()
        self._build()
        self.after(100, self._pump)
        self.after(300, self._check_engine)

    # ------------------------------------------------------------ 화면
    def _style(self) -> None:
        s = ttk.Style(self)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        self.option_add("*Font", (FONT, 10))
        s.configure(".", font=(FONT, 10))
        s.configure("Head.TLabel", font=(FONT, 16, "bold"), foreground=INK)
        s.configure("Sub.TLabel", foreground="#666666")
        s.configure("Sec.TLabelframe.Label", font=(FONT, 10, "bold"))
        s.configure("Go.TButton", font=(FONT, 11, "bold"), padding=(18, 8),
                    background=INK, foreground=GOLD)
        s.map("Go.TButton", background=[("active", "#333333"), ("disabled", "#999999")])
        s.configure("gold.Horizontal.TProgressbar", background=GOLD)

    def _build(self) -> None:
        pad = {"padx": 14, "pady": 6}
        top = ttk.Frame(self)
        top.pack(fill="x", padx=14, pady=(12, 0))
        bar = tk.Frame(top, bg=GOLD, width=5, height=30)
        bar.pack(side="left", fill="y", padx=(0, 10))
        head = ttk.Frame(top)
        head.pack(side="left", fill="x")
        tk.Label(head, text=TITLE, font=(FONT, 17, "bold"), fg=INK,
                 bg=ttk.Style(self).lookup("TFrame", "background")).pack(anchor="w")
        top = head
        ttk.Label(top, text="채널 주소 하나로 전체 자막을 텍스트로 — 영상은 받지 않습니다.",
                  style="Sub.TLabel").pack(anchor="w")

        # 1. 주소
        f1 = ttk.LabelFrame(self, text=" 1. 채널·영상 주소 ", style="Sec.TLabelframe")
        f1.pack(fill="x", **pad)
        self.url = tk.StringVar()
        e = ttk.Entry(f1, textvariable=self.url)
        e.pack(fill="x", padx=10, pady=(8, 2))
        e.focus_set()
        ttk.Label(f1, text="예) https://www.youtube.com/@채널이름   ·   @채널이름   ·   영상·재생목록 주소도 됩니다",
                  style="Sub.TLabel").pack(anchor="w", padx=10, pady=(0, 8))

        # 2. 범위
        f2 = ttk.LabelFrame(self, text=" 2. 받을 범위 ", style="Sec.TLabelframe")
        f2.pack(fill="x", **pad)
        self.mode = tk.StringVar(value="all")
        r = ttk.Frame(f2)
        r.pack(fill="x", padx=10, pady=(8, 2))
        ttk.Radiobutton(r, text="전체", value="all", variable=self.mode, command=self._mode_changed).pack(side="left")
        ttk.Radiobutton(r, text="최근", value="recent", variable=self.mode, command=self._mode_changed).pack(side="left", padx=(16, 0))
        self.recent = tk.StringVar(value="20")
        self.recent_e = ttk.Spinbox(r, from_=1, to=5000, width=6, textvariable=self.recent)
        self.recent_e.pack(side="left", padx=4)
        ttk.Label(r, text="개").pack(side="left")
        ttk.Radiobutton(r, text="기간", value="date", variable=self.mode, command=self._mode_changed).pack(side="left", padx=(16, 0))
        self.d_from, self.d_to = tk.StringVar(), tk.StringVar()
        self.d_from_e = ttk.Entry(r, textvariable=self.d_from, width=12)
        self.d_from_e.pack(side="left", padx=4)
        ttk.Label(r, text="~").pack(side="left")
        self.d_to_e = ttk.Entry(r, textvariable=self.d_to, width=12)
        self.d_to_e.pack(side="left", padx=4)
        ttk.Radiobutton(r, text="목록에서 고르기", value="pick", variable=self.mode, command=self._mode_changed).pack(side="left", padx=(16, 0))
        ttk.Label(f2, text="기간 예) 2025-01-01 ~ 2025-12-31  (한쪽만 비우면 그 이후·이전 전부)",
                  style="Sub.TLabel").pack(anchor="w", padx=10)

        self.pick = ttk.Frame(f2)
        pr = ttk.Frame(self.pick)
        pr.pack(fill="x", pady=(4, 4))
        self.list_btn = ttk.Button(pr, text="목록 불러오기", command=self.load_list)
        self.list_btn.pack(side="left")
        self.list_dates = tk.BooleanVar(value=False)
        ttk.Checkbutton(pr, text="날짜도 함께 (느림)", variable=self.list_dates).pack(side="left", padx=8)
        ttk.Button(pr, text="전체 선택", command=lambda: self.tree.selection_set(self.tree.get_children())).pack(side="right")
        ttk.Button(pr, text="선택 해제", command=lambda: self.tree.selection_remove(self.tree.selection())).pack(side="right", padx=4)
        tf = ttk.Frame(self.pick)
        tf.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tf, columns=("date", "title"), show="headings", height=7, selectmode="extended")
        self.tree.heading("date", text="날짜")
        self.tree.heading("title", text="제목  (Ctrl·Shift 로 여러 개 선택)")
        self.tree.column("date", width=96, stretch=False, anchor="center")
        self.tree.column("title", width=600)
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.pick_info = ttk.Label(self.pick, text="", style="Sub.TLabel")
        self.pick_info.pack(anchor="w")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._pick_count())

        # 3. 옵션
        f3 = ttk.LabelFrame(self, text=" 3. 옵션 ", style="Sec.TLabelframe")
        f3.pack(fill="x", **pad)
        o = ttk.Frame(f3)
        o.pack(fill="x", padx=10, pady=8)
        ttk.Label(o, text="자막 언어").pack(side="left")
        self.lang = tk.StringVar(value="한국어")
        ttk.Combobox(o, textvariable=self.lang, values=list(core.LANG_PRESETS), state="readonly", width=14).pack(side="left", padx=6)
        self.gentle = tk.BooleanVar(value=True)
        ttk.Checkbutton(o, text="천천히 받기 (429 차단 방지 · 권장)", variable=self.gentle).pack(side="left", padx=(16, 0))
        self.tc = tk.BooleanVar(value=False)
        ttk.Checkbutton(o, text="타임코드 넣기 [00:01:23]", variable=self.tc).pack(side="left", padx=(16, 0))
        o2 = ttk.Frame(f3)
        o2.pack(fill="x", padx=10, pady=(0, 8))
        ttk.Label(o2, text="저장 폴더").pack(side="left")
        self.out = tk.StringVar(value=str(default_out_dir()))
        ttk.Entry(o2, textvariable=self.out).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(o2, text="찾아보기", command=self._browse).pack(side="left")
        ttk.Button(o2, text="열기", command=self._open_out).pack(side="left", padx=(4, 0))

        # 실행 줄
        run = ttk.Frame(self)
        run.pack(fill="x", padx=14, pady=(6, 2))
        self.go = ttk.Button(run, text="▶  추출 시작", style="Go.TButton", command=self.start)
        self.go.pack(side="left")
        self.stop_btn = ttk.Button(run, text="■ 멈추기", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        ttk.Button(run, text="텍스트로 합치기만", command=self.merge_only).pack(side="left", padx=(12, 0))
        ttk.Button(run, text="분석 프롬프트 복사", command=self.copy_prompt).pack(side="left", padx=6)
        ttk.Button(run, text="엔진 업데이트", command=self.update_engine).pack(side="right")

        self.bar = ttk.Progressbar(self, mode="determinate", style="gold.Horizontal.TProgressbar")
        self.bar.pack(fill="x", padx=14, pady=(8, 2))
        self.status = ttk.Label(self, text="대기 중", style="Sub.TLabel")
        self.status.pack(anchor="w", padx=14)

        lf = ttk.Frame(self)
        lf.pack(fill="both", expand=True, padx=14, pady=(4, 12))
        self.log = tk.Text(lf, height=10, wrap="word", bg="#FAFAF7", relief="flat",
                           font=("Consolas" if sys.platform == "win32" else "Menlo", 9))
        lsb = ttk.Scrollbar(lf, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=lsb.set, state="disabled")
        self.log.tag_configure("note", foreground="#8A6A1F", font=(FONT, 10, "bold"))
        self.log.tag_configure("err", foreground="#B00020")
        self.log.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")
        self._mode_changed()

    def _mode_changed(self) -> None:
        m = self.mode.get()
        self.recent_e.configure(state="normal" if m == "recent" else "disabled")
        for w in (self.d_from_e, self.d_to_e):
            w.configure(state="normal" if m == "date" else "disabled")
        if m == "pick":
            self.pick.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        else:
            self.pick.pack_forget()

    def _browse(self) -> None:
        d = filedialog.askdirectory(initialdir=self.out.get() or str(Path.home()))
        if d:
            self.out.set(d)

    def _open_out(self) -> None:
        p = Path(self.out.get())
        p.mkdir(parents=True, exist_ok=True)
        open_path(p)

    def _pick_count(self) -> None:
        self.pick_info.configure(text=f"{len(self.tree.selection())}개 선택 / 전체 {len(self.list_items)}개")

    # ------------------------------------------------------------ 로그·큐
    def write(self, text: str, tag: str | None = None) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip("\n") + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _pump(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                getattr(self, f"_on_{kind}")(payload)
        except queue.Empty:
            pass
        self.after(100, self._pump)

    def _on_log(self, line: str) -> None:
        tag = "err" if line.startswith("ERROR") else None
        self.write(line, tag)

    def _on_note(self, text: str) -> None:
        self.write("※ " + text, "note")

    def _on_status(self, text: str) -> None:
        self.status.configure(text=text)

    def _on_progress(self, pair: tuple[int, int]) -> None:
        i, n = pair
        self.bar.configure(maximum=n, value=i - 1)
        self.status.configure(text=f"{i} / {n} 번째 영상 확인 중…")

    def _on_list_row(self, item: dict) -> None:
        self.list_items.append(item)
        d = item["date"]
        self.tree.insert("", "end", iid=item["id"], values=(f"{d[:4]}-{d[4:6]}-{d[6:]}" if d else "", item["title"]))
        self._pick_count()

    def _on_done(self, fn) -> None:
        fn()

    # ------------------------------------------------------------ 엔진
    def _check_engine(self) -> None:
        eng = core.find_engine()
        if eng:
            self.write(f"엔진 확인: {eng}")
            return
        if messagebox.askyesno(TITLE, "자막을 받는 무료 엔진(yt-dlp)이 아직 없습니다.\n"
                               "공식 배포처(GitHub)에서 받아 이 프로그램 전용 폴더에 둘까요? (약 20MB, 최초 1회)"):
            self.install_engine()

    def install_engine(self) -> None:
        dest = core.app_data_dir() / core.engine_filename()

        def work() -> None:
            self.q.put(("status", "엔진 받는 중…"))
            tmp = dest.with_suffix(".part")
            try:
                urllib.request.urlretrieve(core.engine_download_url(), tmp)
                tmp.replace(dest)
                if sys.platform != "win32":
                    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                self.q.put(("log", f"엔진 설치 완료: {dest}"))
                self.q.put(("status", "준비 완료"))
            except Exception as ex:  # noqa: BLE001
                self.q.put(("log", f"ERROR 엔진 받기 실패: {ex}"))
                self.q.put(("note", "인터넷 연결을 확인하거나, 가이드북 04장대로 yt-dlp를 직접 설치하세요."))
                self.q.put(("status", "엔진 없음"))

        threading.Thread(target=work, daemon=True).start()

    def update_engine(self) -> None:
        eng = core.find_engine()
        if not eng:
            self.install_engine()
            return
        if self.proc:
            messagebox.showinfo(TITLE, "작업이 끝난 뒤 업데이트하세요.")
            return
        self.write("엔진 업데이트 확인 중…")
        self._run([str(eng), "-U"], on_line=lambda l: self.q.put(("log", l)), on_end=lambda rc: None)

    # ------------------------------------------------------------ 실행 공통
    def _run(self, cmd: list[str], on_line, on_end) -> None:
        def work() -> None:
            rc = -1
            try:
                env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
                self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, env=env)
                assert self.proc.stdout
                for raw in self.proc.stdout:
                    on_line(core.decode_line(raw).rstrip("\r\n"))
                rc = self.proc.wait()
            except FileNotFoundError:
                self.q.put(("log", "ERROR 엔진(yt-dlp)을 찾지 못했습니다."))
            finally:
                self.proc = None
                self.q.put(("done", lambda: on_end(rc)))

        threading.Thread(target=work, daemon=True).start()

    def _busy(self, on: bool) -> None:
        self.go.configure(state="disabled" if on else "normal")
        self.list_btn.configure(state="disabled" if on else "normal")
        self.stop_btn.configure(state="normal" if on else "disabled")

    def stop(self) -> None:
        if self.proc:
            self.stopping = True
            if sys.platform == "win32":
                # yt-dlp.exe 는 실행기+본체 두 프로세스라 terminate() 로는 본체가 계속 돈다 → 트리째 종료
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)],
                               capture_output=True, creationflags=NO_WINDOW)
            else:
                self.proc.terminate()
            self.write("멈추는 중… (받은 자막은 그대로 남고, 다시 시작하면 이어받습니다)", "note")

    # ------------------------------------------------------------ 목록
    def load_list(self) -> None:
        eng = core.find_engine()
        if not eng:
            self._check_engine()
            return
        try:
            url = core.normalize_url(self.url.get())
        except ValueError as ex:
            messagebox.showwarning(TITLE, str(ex))
            return
        self.tree.delete(*self.tree.get_children())
        self.list_items.clear()
        self._busy(True)
        self.stopping = False
        self.bar.configure(mode="indeterminate")
        self.bar.start(12)
        self.status.configure(text="영상 목록 불러오는 중…")
        self.write(f"목록 불러오기: {url}")
        seen_notes: set[str] = set()

        def on_line(line: str) -> None:
            item = core.parse_list_line(line)
            if item:
                self.q.put(("list_row", item))
                return
            note = core.diagnose(line)
            if note and note not in seen_notes:
                seen_notes.add(note)
                self.q.put(("note", note))
            if line.startswith("ERROR"):
                self.q.put(("log", line))

        def on_end(rc: int) -> None:
            self.bar.stop()
            self.bar.configure(mode="determinate", value=0)
            self._busy(False)
            self.status.configure(text=f"목록 {len(self.list_items)}개 — 받을 영상을 고른 뒤 [추출 시작]")
            self.write(f"목록 {len(self.list_items)}개 불러옴")

        self._run([str(eng)] + core.build_list_args(url, self.list_dates.get(), None), on_line, on_end)

    # ------------------------------------------------------------ 추출
    def _make_job(self) -> core.Job | None:
        try:
            url = core.normalize_url(self.url.get())
        except ValueError as ex:
            if self.mode.get() != "pick":
                messagebox.showwarning(TITLE, str(ex))
                return None
            url = ""
        out = Path(self.out.get().strip() or default_out_dir())
        out.mkdir(parents=True, exist_ok=True)
        job = core.Job(url=url, out_dir=out, langs=core.LANG_PRESETS[self.lang.get()], gentle=self.gentle.get())
        m = self.mode.get()
        try:
            if m == "recent":
                job.recent_n = max(1, int(self.recent.get()))
            elif m == "date":
                job.date_after = core.parse_date(self.d_from.get())
                job.date_before = core.parse_date(self.d_to.get())
                if not (job.date_after or job.date_before):
                    raise ValueError("시작일이나 종료일 중 하나는 넣어 주세요.")
                if job.date_after and job.date_before and job.date_after > job.date_before:
                    raise ValueError("시작일이 종료일보다 늦습니다.")
            elif m == "pick":
                sel = self.tree.selection()
                if not sel:
                    raise ValueError("목록을 불러와 받을 영상을 하나 이상 고르세요.")
                f = out / "고른URL.txt"
                f.write_text("\n".join(f"https://www.youtube.com/watch?v={i}" for i in sel) + "\n", encoding="utf-8")
                job.urls_file = f
        except ValueError as ex:
            messagebox.showwarning(TITLE, str(ex))
            return None
        return job

    def start(self) -> None:
        eng = core.find_engine()
        if not eng:
            self._check_engine()
            return
        job = self._make_job()
        if not job:
            return
        warn = core.cloud_folder_warning(job.out_dir)
        if warn and not messagebox.askyesno(TITLE, warn + "\n\n그래도 이 폴더에 받을까요?"):
            return
        self._busy(True)
        self.stopping = False
        self.bar.configure(value=0, maximum=1)
        self.status.configure(text="시작하는 중…")
        self.write("")
        self.write(f"추출 시작 → {job.out_dir}")
        counts = {"subs": 0}
        seen_notes: set[str] = set()

        def on_line(line: str) -> None:
            p = core.parse_progress(line)
            if p:
                self.q.put(("progress", p))
            if "Writing video subtitles to:" in line:
                counts["subs"] += 1
                self.q.put(("log", "  ✓ " + Path(line.split(":", 1)[1].strip()).name))
                return
            if "has already been recorded in the archive" in line:
                self.q.put(("log", "  · 이미 받음 — 건너뜀"))
                return
            note = core.diagnose(line)
            if note and note not in seen_notes:
                seen_notes.add(note)
                self.q.put(("note", note))
            if line.startswith(("ERROR", "[download] Downloading item", "[download] Finished")) or "Stopping" in line:
                self.q.put(("log", line))

        def on_end(rc: int) -> None:
            self.bar.configure(value=self.bar.cget("maximum"))
            head = "멈춤" if self.stopping else "추출 끝"
            self.write(f"{head} — 이번에 받은 자막 {counts['subs']}개", "note")
            self._busy(False)
            self._merge(job.out_dir, auto=True)

        self._run([str(eng)] + core.build_download_args(job), on_line, on_end)

    # ------------------------------------------------------------ 병합
    def merge_only(self) -> None:
        d = filedialog.askdirectory(title="자막(.json3/.srt/.vtt)이 있는 폴더", initialdir=self.out.get())
        if d:
            self._merge(Path(d), auto=False)

    def _merge(self, folder: Path, auto: bool) -> None:
        try:
            r = core.merge_folder(folder, timecodes=self.tc.get())
        except Exception as ex:  # noqa: BLE001
            self.write(f"ERROR 합치기 실패: {ex}", "err")
            return
        if r.videos == 0:
            self.status.configure(text="합칠 자막이 없습니다")
            self.write("이 폴더에 자막 파일이 없습니다.", "note")
            return
        self.status.configure(text=f"완료 — 영상 {r.videos}개, {r.chars:,}자 → {core.MERGED_NAME}")
        self.write(f"합치기 완료: {r.merged}  (영상 {r.videos}개 · {r.chars:,}자)", "note")
        self.write(f"영상별 텍스트: {folder / core.TEXT_DIR}")
        if r.chunks:
            self.write(f"Claude 한도를 넘지 않게 {len(r.chunks)}묶음으로도 나눴습니다: {folder / core.CHUNK_DIR}")
        if r.empty:
            self.write(f"내용이 빈 자막 {len(r.empty)}개는 제외했습니다.")
        if auto and messagebox.askyesno(TITLE, f"영상 {r.videos}개의 스크립트를 「{core.MERGED_NAME}」로 합쳤습니다.\n폴더를 열까요?"):
            open_path(folder)

    def copy_prompt(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(ANALYZER_PROMPT)
        self.write("분석 프롬프트를 복사했습니다. Claude에 먼저 붙여넣고, 이어서 전체스크립트.txt(또는 분석용 묶음)를 넣으세요.", "note")


def main() -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    App().mainloop()


if __name__ == "__main__":
    main()
