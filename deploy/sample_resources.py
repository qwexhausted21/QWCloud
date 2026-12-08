"""Sample one Linux process and the storage filesystem; no credentials or paths in output."""

import argparse
import csv
import os
from pathlib import Path
import sys
import time


def snapshot(pid):
    # comm in /proc/PID/stat may contain spaces and parentheses.
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    ticks = int(fields[11]) + int(fields[12])  # utime + stime (fields 14, 15)
    start = int(fields[19])  # starttime, field 22; detect PID reuse
    rss = int(fields[21]) * os.sysconf("SC_PAGE_SIZE")
    return start, ticks, rss


def main():
    p = argparse.ArgumentParser(description="CSV: CPU % одного ядра, RSS и диск за интервал 1 с")
    p.add_argument("pid", type=int, help="PID обслуживающего процесса Uvicorn")
    p.add_argument("storage", help="путь к каталогу хранения")
    p.add_argument("--seconds", type=int, default=30)
    args = p.parse_args()
    if args.pid <= 0 or args.seconds < 1:
        p.error("PID и длительность должны быть положительными")
    rows = csv.writer(sys.stdout, lineterminator="\n")
    rows.writerow(["elapsed_s", "cpu_pct_one_core", "rss_bytes", "fs_total_bytes",
                   "fs_used_bytes", "fs_available_bytes"])
    hz = os.sysconf("SC_CLK_TCK")
    start, prev_ticks, _ = snapshot(args.pid)
    base = prev_time = time.monotonic()
    for _ in range(args.seconds):
        time.sleep(1)
        current_start, ticks, rss = snapshot(args.pid)
        if current_start != start:
            sys.exit("PID сменился, серия измерений прекращена.")
        now = time.monotonic()
        cpu = (ticks - prev_ticks) * 100 / (hz * (now - prev_time))
        st = os.statvfs(args.storage)
        rows.writerow([round(now - base, 2), round(cpu, 2), rss, st.f_blocks * st.f_frsize,
                       (st.f_blocks - st.f_bfree) * st.f_frsize, st.f_bavail * st.f_frsize])
        sys.stdout.flush()
        prev_time, prev_ticks = now, ticks


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, IndexError):
        sys.exit("Нет доступа к данным процесса или хранилища. Метрики не получены.")
