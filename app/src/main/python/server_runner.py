"""
後端伺服器背景執行緒啟動器 (Server Runner)

作用：讓 Android 的 Kotlin 原生程式能透過 Chaquopy 在背景執行緒啟動 Python Bottle 伺服器。
好比在手機背景悄悄架設一個微型網站，專門提供前端網頁各種地圖計算與語音資訊。
"""
import os
import threading
import socket
import socketserver
from wsgiref.simple_server import make_server, WSGIServer, WSGIRequestHandler
from bottle import run, ServerAdapter


class _QuietWSGIHandler(WSGIRequestHandler):
    """關閉每次請求的 stderr 列印開銷，避免高頻 GPS 與轉向 API 寫入日誌拖慢執行緒"""
    def log_message(self, format, *args):
        return


class _ThreadingWSGIServer(socketserver.ThreadingMixIn, WSGIServer):
    """多執行緒並發 WSGI 伺服器：每個請求獨立 daemon 執行緒，防止請求排隊阻塞"""
    daemon_threads = True
    allow_reuse_address = True


class ThreadedWSGIRefServer(ServerAdapter):
    """
    【多執行緒 Bottle 伺服器轉接器】
    生活化比喻：原本只有一個櫃檯人員同時只能服務一位客人，
    改成多櫃檯併發服務，定位更新、轉向與圖資查詢互不阻塞。
    """
    def run(self, handler):
        httpd = make_server(
            self.host,
            self.port,
            handler,
            server_class=_ThreadingWSGIServer,
            handler_class=_QuietWSGIHandler
        )
        httpd.serve_forever()

def is_server_alive(host="127.0.0.1", port=8000):
    """
    確認 Bottle HTTP 伺服器是否真正處於存活且能回應請求之狀態
    
    採兩階段快速驗證：
    1. 先以 40ms 超時進行純 TCP 連線，若未開埠 1ms 內立即回傳 False，不阻礙冷啟動。
    2. 若 TCP 通暢，再以輕量 HTTP 請求驗證 /api/status 回應，確認非殭屍通訊埠。
    """
    try:
        sock = socket.create_connection((host, port), timeout=0.04)
        sock.close()
    except Exception:
        return False

    import urllib.request
    try:
        url = f"http://{host}:{port}/api/status"
        req = urllib.request.Request(url, headers={'User-Agent': 'NMapWarmup/1.0'})
        with urllib.request.urlopen(req, timeout=0.15) as response:
            return response.status in (200, 404)
    except Exception:
        return False

def start_server_in_background(host="127.0.0.1", port=8000, data_dir=None):
    """
    在背景守護執行緒 (Daemon Thread) 啟動 Bottle HTTP 伺服器
    
    @param host 監聽的主機位址（預設 127.0.0.1 本機）
    @param port 監聽的通訊埠（預設 8000）
    @param data_dir 自訂資料庫儲存目錄（Android 內部/外部儲存空間路徑）
    """
    if data_dir:
        os.environ["NMAP_DATA_DIR"] = str(data_dir)
        try:
            os.makedirs(data_dir, exist_ok=True)
        except Exception:
            pass

    # 若該 Port 已經有正常服務回應 HTTP，直接返回既有服務
    if is_server_alive(host, port):
        import logging
        logging.info(f"Bottle HTTP server is already responding on port {port}, reusing existing instance.")
        return None
        
    def _run():
        try:
            from server import app
            # 啟動多執行緒靜默 Bottle 伺服器，消除單執行緒請求排隊阻塞
            run(app, host=host, port=port, server=ThreadedWSGIRefServer, quiet=True)
        except OSError as e:
            # 若發生通訊埠佔用衝突且服務已活則忽略，其餘錯誤照常記錄
            if "Address already in use" in str(e) or "10048" in str(e) or "98" in str(e):
                import logging
                logging.warning(f"Port {port} address already in use: {e}")
            else:
                import logging
                logging.error(f"Bottle server startup error: {e}")
        except Exception as e:
            import logging
            logging.error(f"Unexpected server startup exception: {e}")
    
    # 建立背景守護執行緒，當主 App 關閉時此執行緒會自動退出
    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


