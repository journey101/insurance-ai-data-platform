"""대시보드·사례 검색 화면 로컬 실행 (Python 표준 라이브러리만 사용)

    python serve.py          # Windows
    python3 serve.py         # macOS·Linux
    python serve.py --no-browser --port 8080
"""
import argparse
import functools
import http.server
import os
import socketserver
import sys
import threading
import webbrowser

HOST = "127.0.0.1"
ROOT = os.path.dirname(os.path.abspath(__file__))


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def start(port, tries=20):
    handler = functools.partial(QuietHandler, directory=ROOT)
    for p in range(port, port + tries):
        try:
            return Server((HOST, p), handler), p
        except OSError:
            continue
    sys.exit(f"{port}~{port + tries - 1} 포트가 모두 사용 중입니다. --port 로 다른 포트를 지정하세요.")


def open_browser(url):
    try:
        if not webbrowser.open(url):
            print(f"브라우저를 자동으로 열지 못했습니다. 주소창에 {url} 을 입력하세요.")
    except Exception:
        print(f"브라우저를 자동으로 열지 못했습니다. 주소창에 {url} 을 입력하세요.")


def main():
    ap = argparse.ArgumentParser(description="대시보드·사례 검색 화면 로컬 실행")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true", help="브라우저 자동 열기 끄기")
    args = ap.parse_args()

    httpd, port = start(args.port)
    base = f"http://{HOST}:{port}"
    print("손해보험 AI 데이터 플랫폼 로컬 서버")
    print(f"  사례 검색 : {base}/search.html")
    print(f"  대시보드  : {base}/")
    print("  종료      : Ctrl + C")
    sys.stdout.flush()

    if not args.no_browser:
        threading.Timer(0.5, open_browser, args=(f"{base}/search.html",)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료했습니다.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
