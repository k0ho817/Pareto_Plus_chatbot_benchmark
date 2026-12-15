#!/usr/bin/env python3
"""
GitHub Copilot Chat 출력 로그에서 모델 호출(ccreq) 줄을 뽑아 표로 정리한다.

  python copilot_log_summary.py copilot.log
  python copilot_log_summary.py copilot.log --csv out.csv

출력: 시각, 결과(success/length/cancelled), 요청 모델 -> 실제 모델, 소요 시간,
     직전 호출과의 간격. 간격이 60초를 넘으면 '모델 호출 없는 대기'로 표시한다.
"""
import argparse
import csv
import glob
import os
import re
import sys
from datetime import datetime

CCREQ = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}) \[info\] ccreq:\S+ \| "
    r"(?P<status>\w+) \| (?P<model>[^|]+?) \| (?P<ms>\d+)ms"
)
REQID = re.compile(r"requestId: \[(?P<id>[^\]]+)\]")
SUMMARIZER = re.compile(r"\[ConversationHistorySummarizer\]")


def find_latest_copilot_log():
    """VS Code 로그 폴더에서 가장 최근의 Copilot Chat 로그 파일을 찾는다 (macOS / Windows / Linux)."""
    home = os.path.expanduser("~")
    roots = [
        os.path.join(home, "Library", "Application Support", "Code", "logs"),
        os.path.join(os.environ.get("APPDATA", ""), "Code", "logs"),
        os.path.join(home, ".config", "Code", "logs"),
    ]
    hits = []
    for root in roots:
        if os.path.isdir(root):
            hits += glob.glob(os.path.join(root, "**", "*Copilot Chat*.log"), recursive=True)
    return max(hits, key=os.path.getmtime) if hits else None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("log")
    p.add_argument("--csv")
    a = p.parse_args()

    if not os.path.isfile(a.log):
        found = find_latest_copilot_log()
        if not found:
            sys.exit(f"'{a.log}' 파일이 없고, VS Code 로그 폴더에서도 Copilot Chat 로그를 찾지 못했습니다.\n"
                     f"출력 패널의 GitHub Copilot Chat 로그를 복사해 '{a.log}'로 저장해 주세요.")
        print(f"'{a.log}'이(가) 없어 최신 Copilot Chat 로그를 사용합니다:\n  {found}\n")
        a.log = found

    rows, last_reqid, summarizer_seen, prev_end = [], None, False, None
    with open(a.log, encoding="utf-8", errors="replace") as f:
        for line in f:
            if SUMMARIZER.search(line):
                summarizer_seen = True
            m = REQID.search(line)
            if m:
                last_reqid = m.group("id")
            m = CCREQ.match(line)
            if not m:
                continue
            end = datetime.strptime(m.group("ts"), "%Y-%m-%d %H:%M:%S.%f")
            ms = int(m.group("ms"))
            start_s = end.timestamp() - ms / 1000
            gap = None if prev_end is None else round(start_s - prev_end, 1)
            rows.append({
                "end_time": m.group("ts"),
                "status": m.group("status"),
                "model": m.group("model").strip(),
                "duration_s": round(ms / 1000, 2),
                "gap_before_s": gap,
                "request_id": last_reqid if m.group("status") != "cancelled" else "",
                "after_summarizer": summarizer_seen,
            })
            prev_end, last_reqid, summarizer_seen = end.timestamp(), None, False

    if not rows:
        sys.exit("ccreq 줄을 찾지 못했습니다. Copilot Chat 출력 로그인지 확인하세요.")

    print(f"{'종료 시각':<24}{'결과':<11}{'소요(s)':>8}{'앞 간격(s)':>11}  모델 / 요청 ID")
    for r in rows:
        flag = "  ← 모델 호출 없는 대기" if (r["gap_before_s"] or 0) > 60 else ""
        mark = " [요약 후]" if r["after_summarizer"] else ""
        print(f"{r['end_time']:<24}{r['status']:<11}{r['duration_s']:>8}{str(r['gap_before_s']):>11}  "
              f"{r['model']} {r['request_id']}{mark}{flag}")

    total_llm = sum(r["duration_s"] for r in rows)
    print(f"\n모델 호출 {len(rows)}회, 호출 시간 합계 {total_llm:.1f}s, "
          f"length 잘림 {sum(r['status'] == 'length' for r in rows)}회")

    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"저장: {a.csv}")


if __name__ == "__main__":
    main()
