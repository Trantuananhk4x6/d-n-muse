"""Command line: doctor | run | status | join | report."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .client import ApiError, MuseClient
from .config import Settings, load_settings
from .errors import FactoryError
from .jobs import load_jobs
from .media import require
from .runner import Runner, batch_dir, join_groups, write_report
from .store import Store


def _client(s: Settings) -> MuseClient:
    if not s.api_key:
        raise FactoryError("Chưa có MUSE2API_KEY trong file .env (xem README bước 1)")
    return MuseClient(s.server, s.api_key)


def _logger(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("a", encoding="utf-8")

    def log(msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        fh.write(line + "\n")
        fh.flush()
    return log


def cmd_doctor(s: Settings, _args: argparse.Namespace) -> int:
    ok = True
    for tool in ("ffmpeg", "ffprobe"):
        try:
            print(f"[OK] {tool}: {require(tool)}")
        except FactoryError as exc:
            print(f"[LỖI] {exc}")
            ok = False
    try:
        client = _client(s)
        ready = client.ready()
        print(f"[OK] server {s.server}: {ready.get('status')}, trình duyệt chạy: {ready.get('browser_running')}")
        data = client.accounts()
        accounts = data.get("accounts") or []
        stats = data.get("stats") or {}
        print(f"[{'OK' if accounts else 'LỖI'}] tài khoản Muse: {len(accounts)} "
              f"(khoẻ {stats.get('healthy', '?')}, lỗi {stats.get('bad', '?')}, "
              f"sắp hết hạn {stats.get('expiring', '?')})")
        for acc in accounts:
            flag = "bật" if acc.get("enabled", True) else "tắt"
            print(f"     - {acc.get('label') or acc.get('id')}: {flag}, ok={acc.get('ok')}, "
                  f"cookie chính={'có' if acc.get('essential_ok') else 'THIẾU'}")
        if not accounts:
            print("     → Mở http://127.0.0.1:18610/admin để nhập tài khoản (README bước 3)")
            ok = False
        elif s.max_inflight > max(1, len(accounts)) * 2:
            print(f"[CẢNH BÁO] max_inflight={s.max_inflight} cao so với {len(accounts)} tài khoản")
    except (FactoryError, ApiError) as exc:
        print(f"[LỖI] {exc}")
        ok = False
    print("=> Sẵn sàng chạy." if ok else "=> Chưa sẵn sàng, sửa các dòng [LỖI] ở trên.")
    return 0 if ok else 1


def cmd_run(s: Settings, args: argparse.Namespace) -> int:
    csv_path = Path(args.csv).resolve()
    batch = args.batch or csv_path.stem
    specs = load_jobs(csv_path, s.default_aspect, s.default_duration)
    if args.dry_run:
        print(f"CSV hợp lệ: {len(specs)} job, lô '{batch}'")
        for spec in specs[:20]:
            groups = f" nhóm {spec.group}#{spec.order}" if spec.group else ""
            print(f"  {spec.job_id} [{spec.aspect} {spec.duration}s{groups}] {spec.prompt[:90]}")
        return 0
    store = Store(s.db_path)
    try:
        counts = store.sync(batch, specs)
        if args.retry_failed:
            counts["retry"] = store.reset_failed(batch)
        print(f"Lô '{batch}': {len(specs)} job — mới {counts['new']}, đổi nội dung {counts['changed']}, "
              f"giữ {counts['kept']}" + (f", chạy lại lỗi {counts['retry']}" if args.retry_failed else ""))
        client = _client(s)
        try:
            client.ready()
        except ApiError as exc:
            raise FactoryError(f"Server muse2api chưa chạy: {exc}\n  → chạy: start.bat") from None
        log = _logger(batch_dir(s, batch) / "run.log")
        outcome = Runner(s, client, store, batch, refs_dir=csv_path.parent, log=log).run()
        report = write_report(s, store, batch)
        if args.join and not outcome.interrupted:
            join_groups(s, store, batch, log, loudnorm=not args.no_loudnorm)
        c = outcome.counts
        log(f"Kết quả: xong {c['done']}, lỗi {c['failed']}, chờ {c['pending']}, đang chạy {c['running']}"
            f" — báo cáo: {report}")
        if outcome.fatal:
            log("Sửa lỗi tài khoản rồi chạy lại đúng lệnh này, job đã xong sẽ không chạy lại.")
            return 2
        return 0 if c["failed"] == 0 and not outcome.interrupted else 1
    finally:
        store.close()


def cmd_status(s: Settings, args: argparse.Namespace) -> int:
    store = Store(s.db_path)
    try:
        batches = [args.batch] if args.batch else store.batches()
        if not batches:
            print("Chưa có lô nào.")
        for batch in batches:
            c = store.counts(batch)
            print(f"{batch}: xong {c['done']} | lỗi {c['failed']} | chờ {c['pending']} | đang chạy {c['running']}")
            if args.batch:
                for r in store.rows(batch, "failed"):
                    print(f"   ✗ {r.job_id}: {r.error}")
    finally:
        store.close()
    return 0


def cmd_join(s: Settings, args: argparse.Namespace) -> int:
    store = Store(s.db_path)
    try:
        made = join_groups(s, store, args.batch, loudnorm=not args.no_loudnorm)
        print(f"Đã có {len(made)} video thành phẩm trong {batch_dir(s, args.batch) / 'final'}")
    finally:
        store.close()
    return 0


def cmd_report(s: Settings, args: argparse.Namespace) -> int:
    store = Store(s.db_path)
    try:
        print(write_report(s, store, args.batch))
    finally:
        store.close()
    return 0


def cmd_studio(s: Settings, args: argparse.Namespace) -> int:
    from .studio import serve
    serve(s, port=args.port, open_browser=not args.no_browser, lan=args.lan)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mf", description="Muse Factory — render video Muse hàng loạt")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="kiểm tra ffmpeg, server, tài khoản")

    r = sub.add_parser("run", help="chạy một file CSV (chạy lại để làm tiếp)")
    r.add_argument("csv")
    r.add_argument("--batch", help="tên lô (mặc định = tên file CSV)")
    r.add_argument("--inflight", type=int, help="số job chạy cùng lúc")
    r.add_argument("--join", action="store_true", help="nối clip cùng nhóm thành video hoàn chỉnh")
    r.add_argument("--no-loudnorm", action="store_true", help="không chuẩn hoá âm lượng khi nối")
    r.add_argument("--retry-failed", action="store_true", help="cho job lỗi chạy lại từ đầu")
    r.add_argument("--dry-run", action="store_true", help="chỉ đọc và kiểm tra CSV")

    st = sub.add_parser("status", help="xem tiến độ")
    st.add_argument("batch", nargs="?")

    j = sub.add_parser("join", help="nối clip theo nhóm")
    j.add_argument("batch")
    j.add_argument("--no-loudnorm", action="store_true")

    rp = sub.add_parser("report", help="xuất report.csv")
    rp.add_argument("batch")

    sd = sub.add_parser("studio", help="mở giao diện web Muse Studio")
    sd.add_argument("--port", type=int, default=18620)
    sd.add_argument("--no-browser", action="store_true")
    sd.add_argument("--lan", action="store_true", help="cho máy khác cùng wifi vào (cần link có mã)")
    return p


COMMANDS = {"doctor": cmd_doctor, "run": cmd_run, "status": cmd_status,
            "join": cmd_join, "report": cmd_report, "studio": cmd_studio}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings(max_inflight=getattr(args, "inflight", None))
        return COMMANDS[args.cmd](settings, args)
    except FactoryError as exc:
        print(f"LỖI: {exc}", file=sys.stderr)
        return 2
