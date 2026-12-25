"""Privacy-preserving, in-memory operational log summaries."""
import collections
import datetime
import logging

class SafeLogBuffer(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.entries=collections.deque(maxlen=300)
        self.error_count=0
    def emit(self,record):
        # Never retain formatted messages, exception values, tracebacks or arguments.
        # Even arbitrary third-party logging fields can contain credentials.
        try:
            name=next((prefix for prefix in ('bot.runtime','bot.operator_admin','bot','tickets','giveaways','blacklists','discord','asyncio') if record.name == prefix or record.name.startswith(prefix+'.')), 'other')
            raw=record.msg if isinstance(record.msg,str) else ''
            lower=raw.lower()
            categories=(('permission','Permission issue'),('denied','Permission issue'),('timeout','Timeout'),('timed out','Timeout'),('database','Database issue'),('not found','Resource not found'),('missing','Missing resource or configuration'),('connect','Connectivity issue'),('failed','Operation failed'))
            text=next((label for token,label in categories if token in lower), 'Exception recorded' if record.exc_info else ('Error recorded' if record.levelno>=logging.ERROR else 'Warning recorded'))
            timestamp=datetime.datetime.fromtimestamp(record.created,datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
            level='CRITICAL' if record.levelno>=logging.CRITICAL else ('ERROR' if record.levelno>=logging.ERROR else 'WARNING')
            self.entries.append((timestamp,level,name,text))
            if record.levelno>=logging.ERROR and not record.name.startswith('bot.health'):
                self.error_count+=1
        except Exception:
            pass

buffer=SafeLogBuffer()
