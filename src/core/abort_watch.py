"""取消立即生效的两件小工具（替代"等服务器回应后才检查取消标记"的卡顿路径）。

实测结论：requests/urllib3 的 Session.close() 不能中断在途阻塞请求
（连接被检出使用时不归池管），所以分两段处理：
- 等响应头/上传阶段（拿不到 response 对象）：`call_with_cancel` 把请求放到
  僵尸线程，cancel 成立主线程立即返回——僵尸线程等服务器回应或读超时后
  自然消亡（daemon，一次取消最多遗留一个，进程退出即清）。
- 流式读取阶段（有 response 对象）：`ResponseCloser` 轮询 cancel，成立即
  resp.close()，iter_lines/read 立刻抛错断流。
"""
import threading
from typing import Callable, Optional


class AbortedByUser(Exception):
    """call_with_cancel 的取消信号：调用方捕获后按"已取消"语义返回"""


def call_with_cancel(fn: Callable, cancel_check: Optional[Callable[[], bool]],
                     interval: float = 0.1):
    """后台线程执行 fn；cancel_check 成立立即抛 AbortedByUser（不等 fn 结束）。

    fn 正常结束则返回其结果（异常原样抛出）。取消后 fn 成为僵尸线程：
    它仍会在后台等服务器回应，最晚被自己的读超时终结。
    """
    box = {}

    def run():
        try:
            box["ret"] = fn()
        except Exception as e:  # 原样转交主线程
            box["err"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    while t.is_alive():
        t.join(timeout=interval)
        if cancel_check and cancel_check():
            raise AbortedByUser()
    if "err" in box:
        raise box["err"]
    return box.get("ret")


class ResponseCloser:
    """流式读取期间的取消看门狗：cancel 成立即 resp.close() 断流。"""

    def __init__(self, resp, cancel_check: Optional[Callable[[], bool]],
                 interval: float = 0.1):
        self._resp = resp
        self._cancel_check = cancel_check
        self._interval = interval
        self._done = threading.Event()
        self.aborted = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if not self._cancel_check:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._done.wait(self._interval):
            try:
                if self._cancel_check():
                    self.aborted = True
                    try:
                        self._resp.close()
                    except Exception:
                        pass
                    return
            except Exception:
                return

    def stop(self) -> None:
        self._done.set()
