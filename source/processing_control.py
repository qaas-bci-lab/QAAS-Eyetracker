"""Cooperative pause and cancellation for an active processing job."""

from threading import Condition


class ProcessingControl:
    def __init__(self):
        self._condition = Condition()
        self._paused = False
        self._cancelled = False

    def set_paused(self, paused):
        with self._condition:
            if not self._cancelled:
                self._paused = paused
                if not paused:
                    self._condition.notify_all()

    def is_paused(self):
        with self._condition:
            return self._paused

    def is_cancelled(self):
        with self._condition:
            return self._cancelled

    def cancel(self):
        with self._condition:
            self._cancelled = True
            self._paused = False
            self._condition.notify_all()

    def should_stop(self):
        with self._condition:
            self._condition.wait_for(lambda: not self._paused)
            return self._cancelled

    def checkpoint(self):
        if self.should_stop():
            raise InterruptedError('已取消处理')
