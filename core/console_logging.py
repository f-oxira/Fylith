"""Bounded, non-blocking console logging for the Discord event loop.

A paused console can block its writer indefinitely. The daemon writer confines
that delay to a background thread; records may be dropped when its queue fills.
"""
import copy
import logging
import queue
import sys
import threading


class ConsoleFormatter(logging.Formatter):
    def format(self, record):
        try:
            return super().format(record)
        except (TypeError, ValueError):
            # discord.py 2.7 may append a traceback containing %-format tokens
            # to its heartbeat format string before interpolating two arguments.
            # Keep the stack, but don't interpret its source-code placeholders.
            fallback = copy.copy(record)
            if (record.name == 'discord.gateway' and isinstance(record.msg, str)
                    and '\nLoop thread traceback (most recent call last):\n' in record.msg
                    and isinstance(record.args, tuple) and len(record.args) == 2):
                first, stack = record.msg.split('\nLoop thread traceback (most recent call last):\n', 1)
                try:
                    fallback.msg = (first % record.args) + '\nLoop thread traceback (most recent call last):\n' + stack
                except (TypeError, ValueError):
                    fallback.msg = record.msg
            else:
                fallback.msg = str(record.msg)
            fallback.args = ()
            return super().format(fallback)


class AsyncConsoleHandler(logging.Handler):
    def __init__(self, stream=None, capacity=2000):
        super().__init__()
        self.stream = stream if stream is not None else sys.stderr
        self.queue = queue.Queue(maxsize=capacity)
        self.dropped = 0
        self.setFormatter(ConsoleFormatter('%(asctime)s | %(levelname)-7s | %(name)s: %(message)s'))
        self.thread = threading.Thread(target=self._write_loop, name='console-log-writer', daemon=True)
        self.thread.start()

    def emit(self, record):
        try:
            self.queue.put_nowait(copy.copy(record))
        except queue.Full:
            self.dropped += 1

    def _write_loop(self):
        while True:
            record = self.queue.get()
            try:
                text = self.format(record)
                self.stream.write(text + '\n')
                self.stream.flush()
                # Report overflow only after output recovers, and never hold
                # the producer lock while writing to the console.
                self.acquire()
                try:
                    dropped, self.dropped = self.dropped, 0
                finally:
                    self.release()
                if dropped:
                    self.stream.write(f'Console logging dropped {dropped} record(s) while output was blocked or slow.\n')
                    self.stream.flush()
            except Exception:
                # Never report a console failure by synchronously writing to
                # the same potentially blocked stream from the event loop.
                pass
            finally:
                self.queue.task_done()


def configure_console_logging():
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # Replace any default root console handler, not the private operator buffer.
    for handler in list(root.handlers):
        if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
            root.removeHandler(handler)
    handler = AsyncConsoleHandler()
    root.addHandler(handler)
    return handler
