#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
네이버 브랜드스토어 재고 감시 알림기
- 표준 라이브러리만 사용 (pip 설치 불필요)
- 품절 -> 재입고 전환 순간에만 알림 (소리 + OS 알림 + 브라우저 자동 열기 + 텔레그램/디스코드)

사용법:
  python3 naver_stock_watch.py                # 감시 시작
  python3 naver_stock_watch.py --once --debug # 1회 점검 + 감지 신호 덤프 (동작 확인용)
  python3 naver_stock_watch.py --test-alert   # 알림만 테스트
  python3 naver_stock_watch.py --interval 15  # 폴링 주기(초) 변경

휴대폰 푸시(권장) - 실행 전 환경변수 설정:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   또는   DISCORD_WEBHOOK
"""

import argparse
import gzip
import io
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime

# ----------------------------------------------------------------------------
# 감시 대상
# ----------------------------------------------------------------------------
PRODUCTS = [
    ("파워오투 6개", "https://m.brand.naver.com/nongshim/products/13629198472"),
    ("파워오투 24개", "https://m.brand.naver.com/nongshim/products/13678306472"),
    ("파워오투 12개", "https://m.brand.naver.com/nongshim/products/13678298476"),
]

DEFAULT_INTERVAL = 20        # 초. 10초 미만은 차단 위험이 큽니다.
JITTER = 5                   # 주기에 +-JITTER 초 무작위 가산 (봇 탐지 회피가 아니라 서버 부하 분산용)
STAGGER = 2                  # 상품 간 요청 간격(초)
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "naver_stock_watch.log")
ALERT_COOLDOWN = 600         # 같은 상품 재알림 최소 간격(초)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

IS_WIN = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"


# ----------------------------------------------------------------------------
# 로깅
# ----------------------------------------------------------------------------
def log(msg, to_file=True):
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    if to_file:
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------
def fetch(url, timeout=15):
    """(status, body_text) 반환. 실패 시 status는 숫자 또는 None."""
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
            charset = resp.headers.get_content_charset() or "utf-8"
            return resp.status, raw.decode(charset, errors="replace")
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except Exception:
            raw = b""
        return e.code, raw.decode("utf-8", errors="replace")
    except Exception as e:
        return None, "LOCAL_ERROR: %r" % (e,)


# ----------------------------------------------------------------------------
# 재고 판정
# ----------------------------------------------------------------------------
IN_STOCK_AVAIL = ("instock", "limitedavailability", "preorder", "presale", "onlineonly")
OUT_AVAIL = ("outofstock", "soldout", "discontinued", "backorder")


def collect_signals(html):
    """HTML에서 재고 관련 신호를 모두 수집."""
    sig = {}

    # 1) JSON-LD (가장 안정적)
    avails = []
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except Exception:
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            offers = node.get("offers")
            for off in (offers if isinstance(offers, list) else [offers]):
                if isinstance(off, dict) and off.get("availability"):
                    avails.append(str(off["availability"]))
    # 2) 원문에 박혀 있는 availability 문자열 (JSON-LD 파싱 실패 대비)
    for m in re.finditer(r'"availability"\s*:\s*"([^"]+)"', html):
        avails.append(m.group(1))
    if avails:
        sig["availability"] = avails

    # 3) __PRELOADED_STATE__ 등 인라인 JSON 내 필드
    status = re.findall(r'"(?:saleStatus|productSaleStatus|statusType|productStatusType)"\s*:\s*"([A-Z_]+)"', html)
    if status:
        sig["saleStatus"] = sorted(set(status))

    stocks = [int(x) for x in re.findall(r'"stockQuantity"\s*:\s*(\d+)', html)]
    if stocks:
        sig["stockQuantity"] = stocks

    sold = re.findall(r'"(?:soldOut|soldout|isSoldOut)"\s*:\s*(true|false)', html)
    if sold:
        sig["soldOutFlag"] = sorted(set(sold))

    # 4) 화면 문구 (최후의 보루)
    sig["text_품절"] = len(re.findall(r'품\s*절', html))
    sig["text_구매하기"] = len(re.findall(r'구매하기|바로구매|즉시구매', html))
    sig["text_재입고알림"] = len(re.findall(r'재입고\s*알림', html))

    return sig


def verdict(html):
    """('IN'|'OUT'|'UNKNOWN'|'BLOCKED', signals, 설명) 반환."""
    sig = collect_signals(html)

    if "에러페이지" in html or len(html) < 3000:
        return "BLOCKED", sig, "에러/차단 페이지로 보임"

    # (1) availability 우선
    av = [a.lower() for a in sig.get("availability", [])]
    if any(any(k in a for k in IN_STOCK_AVAIL) for a in av):
        return "IN", sig, "availability=InStock"
    if any(any(k in a for k in OUT_AVAIL) for a in av):
        return "OUT", sig, "availability=OutOfStock"

    # (2) 판매상태 + 재고수량
    st = sig.get("saleStatus", [])
    stocks = sig.get("stockQuantity", [])
    if "SALE" in st and stocks and max(stocks) > 0:
        return "IN", sig, "재고 %d개" % max(stocks)
    if any(s in st for s in ("OUTOFSTOCK", "SUSPENSION", "CLOSE", "PROHIBITION")):
        return "OUT", sig, "saleStatus=%s" % ",".join(st)
    if stocks and max(stocks) > 0 and "SALE" in st:
        return "IN", sig, "stock=%d" % max(stocks)
    if stocks and max(stocks) == 0:
        return "OUT", sig, "stock=0"

    # (3) soldOut 플래그
    if sig.get("soldOutFlag") == ["true"]:
        return "OUT", sig, "soldOut=true"
    if sig.get("soldOutFlag") == ["false"]:
        return "IN", sig, "soldOut=false"

    # (4) 문구 기반
    if sig.get("text_재입고알림", 0) > 0 or sig.get("text_품절", 0) > 0:
        return "OUT", sig, "화면에 품절/재입고알림 문구"
    if sig.get("text_구매하기", 0) > 0:
        return "IN", sig, "화면에 구매하기 버튼"

    return "UNKNOWN", sig, "판정 신호 없음"


# ----------------------------------------------------------------------------
# 알림
# ----------------------------------------------------------------------------
def beep(times=12):
    if IS_WIN:
        try:
            import winsound
            for _ in range(times):
                winsound.Beep(1200, 250)
                winsound.Beep(900, 250)
            return
        except Exception:
            pass
    if IS_MAC:
        snd = "/System/Library/Sounds/Sosumi.aiff"
        if os.path.exists(snd) and shutil.which("afplay"):
            for _ in range(times // 2):
                subprocess.run(["afplay", snd], check=False)
            return
    for _ in range(times):
        sys.stdout.write("\a")
        sys.stdout.flush()
        time.sleep(0.35)


def os_notify(title, body):
    try:
        if IS_MAC and shutil.which("osascript"):
            script = 'display notification %s with title %s sound name "Sosumi"' % (
                json.dumps(body, ensure_ascii=False), json.dumps(title, ensure_ascii=False))
            subprocess.run(["osascript", "-e", script], check=False)
        elif IS_WIN:
            ps = (
                "[reflection.assembly]::LoadWithPartialName('System.Windows.Forms')>$null;"
                "$n=New-Object System.Windows.Forms.NotifyIcon;"
                "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
                "$n.ShowBalloonTip(20000,'%s','%s',[System.Windows.Forms.ToolTipIcon]::Warning);"
                "Start-Sleep -Seconds 8"
            ) % (title.replace("'", ""), body.replace("'", ""))
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False)
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            "(New-Object -ComObject SAPI.SpVoice).Speak('재고가 풀렸습니다. 지금 구매하세요.')"],
                           check=False)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", "-u", "critical", title, body], check=False)
    except Exception as e:
        log("OS 알림 실패: %r" % (e,))


def telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    try:
        data = urllib.parse.urlencode({
            "chat_id": chat, "text": text, "disable_web_page_preview": "false"
        }).encode()
        urllib.request.urlopen(
            urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % token, data=data),
            timeout=10).read()
        log("텔레그램 전송 완료")
    except Exception as e:
        log("텔레그램 전송 실패: %r" % (e,))


def discord(text):
    hook = os.environ.get("DISCORD_WEBHOOK")
    if not hook:
        return
    try:
        data = json.dumps({"content": text}).encode()
        req = urllib.request.Request(hook, data=data, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
        log("디스코드 전송 완료")
    except Exception as e:
        log("디스코드 전송 실패: %r" % (e,))


def ntfy(title, text, url):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        return
    try:
        body = json.dumps({"topic": topic, "title": title, "message": text, "priority": 5,
                           "tags": ["rotating_light"], "click": url}).encode("utf-8")
        urllib.request.urlopen(urllib.request.Request("https://ntfy.sh", data=body), timeout=10).read()
        log("ntfy 전송 완료")
    except Exception as e:
        log("ntfy 전송 실패: %r" % (e,))


def open_page(url):
    """상품 페이지를 기본 브라우저로 연다. 실패하면 이유를 로그에 남긴다."""
    errors = []
    try:
        if webbrowser.open(url):
            log("브라우저로 상품 페이지를 열었습니다")
            return True
        errors.append("webbrowser.open 이 False 반환 (기본 브라우저를 못 찾음)")
    except Exception as e:
        errors.append("webbrowser: %r" % (e,))
    try:
        if IS_WIN:
            os.startfile(url)
            log("브라우저로 상품 페이지를 열었습니다 (startfile)")
            return True
        if shutil.which("termux-open-url"):
            subprocess.run(["termux-open-url", url], check=False)
            log("termux-open-url 로 상품 페이지를 열었습니다")
            return True
        if IS_MAC and shutil.which("open"):
            subprocess.run(["open", url], check=False)
            log("브라우저로 상품 페이지를 열었습니다 (open)")
            return True
        if shutil.which("xdg-open"):
            subprocess.run(["xdg-open", url], check=False)
            log("브라우저로 상품 페이지를 열었습니다 (xdg-open)")
            return True
    except Exception as e:
        errors.append("대체 방법: %r" % (e,))
    log("브라우저 열기 실패: %s | 주소를 직접 여세요: %s" % (" / ".join(errors), url))
    return False


def alert(label, url, note=""):
    title = "재고 입고! %s" % label
    body = "%s\n%s" % (note, url)
    log("=" * 60, to_file=False)
    log(">>> 재고 입고 감지: %s  %s" % (label, url))
    log("=" * 60, to_file=False)
    open_page(url)                # 결제까지 최단 경로: 상품 페이지를 즉시 띄움
    os_notify(title, body)
    msg = "🚨 재고 입고!\n%s\n%s\n%s" % (label, note, url)
    telegram(msg)
    discord(msg)
    ntfy(title, "%s - 지금 바로 구매하세요" % note if note else "지금 바로 구매하세요", url)
    beep(12)


# ----------------------------------------------------------------------------
# 메인 루프
# ----------------------------------------------------------------------------
def check_one(label, url, debug=False):
    status, html = fetch(url)
    if status != 200:
        if status == 429:
            return "BLOCKED", "HTTP 429 (요청 과다 — 주기를 늘리세요)"
        return "BLOCKED", "HTTP %s" % status
    v, sig, why = verdict(html)
    if debug:
        log("  [debug] %s -> %s (%s)" % (label, v, why))
        log("  [debug] signals: %s" % json.dumps(sig, ensure_ascii=False)[:1200])
    return v, why


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=DEFAULT_INTERVAL, help="폴링 주기(초)")
    ap.add_argument("--once", action="store_true", help="1회만 점검하고 종료")
    ap.add_argument("--debug", action="store_true", help="감지 신호 상세 출력")
    ap.add_argument("--test-alert", action="store_true", help="알림만 테스트")
    args = ap.parse_args()

    if args.test_alert:
        alert("알림 테스트", PRODUCTS[0][1], note="이것은 테스트입니다")
        return

    if args.interval < 10:
        log("경고: 주기가 10초 미만이면 네이버가 차단(429)할 수 있습니다.")

    log("감시 시작 — 상품 %d개, 주기 %d초 (+-%ds). 로그: %s"
        % (len(PRODUCTS), args.interval, JITTER, LOG_PATH))
    if os.environ.get("NTFY_TOPIC"):
        log("ntfy 푸시 설정됨: 주제 '%s'" % os.environ["NTFY_TOPIC"])
    elif not (os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("DISCORD_WEBHOOK")):
        log("경고: 휴대폰 푸시 미설정 (NTFY_TOPIC 또는 TELEGRAM/DISCORD) — 재고가 풀려도 폰으로 알림이 가지 않습니다")

    last_state = {}
    last_alert = {}
    fails = 0

    while True:
        for label, url in PRODUCTS:
            v, why = check_one(label, url, debug=args.debug)
            prev = last_state.get(label)

            if v == "BLOCKED":
                fails += 1
                log("%-20s 조회 실패: %s" % (label, why))
            elif v == "UNKNOWN":
                log("%-20s 판정 불가: %s  (--debug 로 확인 필요)" % (label, why))
                fails = 0
            else:
                fails = 0
                if v != prev:
                    log("%-20s %s -> %s  (%s)" % (label, prev or "시작", v, why))
                if v == "IN" and prev != "IN":
                    if time.time() - last_alert.get(label, 0) > ALERT_COOLDOWN:
                        alert(label, url, note=why)
                        last_alert[label] = time.time()
                last_state[label] = v

            if not args.once:
                time.sleep(STAGGER)

        if args.once:
            return

        wait = args.interval + random.uniform(-JITTER, JITTER)
        if fails >= 3:
            wait = min(300, wait * (2 ** min(fails - 2, 4)))
            log("연속 실패 %d회 — %.0f초 대기 후 재시도" % (fails, wait))
        time.sleep(max(5, wait))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("감시 종료")
