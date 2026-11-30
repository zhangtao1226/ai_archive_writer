# -*-coding : utf-8 -*-
# @Author   : zhangtao
# @FileName : LoggerDetector.py
# @Desc     : 
# @Time     : 2026/11/9 13:39
# @Software : PyCharm

import os
import re
import time
import logging
from pathlib import Path
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler

from core.config import configs

class LoggerDetector(TimedRotatingFileHandler):
    def __init__(self, filename, when="M", interval=1, backupCount=7, maxBytes=10*1024*1024, encoding="utf-8", delay=False, utc=False):
        super().__init__(filename, when=when, interval=interval, backupCount=backupCount, encoding=encoding, delay=delay, utc=utc)

        self.maxBytes = maxBytes
        self.suffix = "%Y-%m-%d"
        self.extMatch = re.compile(r"^\d{4}-\d{2}-\d{2}(\.\d+)?$")

    def shouldRollover(self, record):
        if self.stream is None:
            self.stream = self._open()

        if self.maxBytes > 0:
            try:
                msg = self.format(record)
                self.stream.seek(0, 2)
                if self.stream.tell() + len(msg.encode(self.encoding)) > self.maxBytes:
                    return 1
            except ValueError:
                return 1

        return super().shouldRollover(record)

    def doRollover(self):
        if self.stream:
            self.stream.close()
            self.stream = None
        base = f"{self.baseFilename}.{datetime.now().strftime(self.suffix)}"
        target = base
        sequence = 1
        while os.path.exists(target):
            target = f"{base}.{sequence}"
            sequence += 1
        try:
            if os.path.exists(self.baseFilename):
                os.rename(self.baseFilename, target)
        finally:
            # 必须推进时间，否则达到时间阈值后每条日志都会再次轮转。
            now = int(time.time())
            self.rolloverAt = self.computeRollover(now)
            while self.rolloverAt <= now:
                self.rolloverAt += self.interval
            if not self.delay:
                self.stream = self._open()

    # 不自动批量删除历史日志，保留供用户手动清理。


def setup_logger(log_dir="logs", log_name="app", max_log_size=10, retention_days=7):
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    log_file_path = os.path.join(log_dir, f"{log_name}.{os.getpid()}.log")

    logger = logging.getLogger(log_name)
    if logger.handlers:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    logger.setLevel(logging.INFO)
    logger.propagate = False

    log_formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(filename)s:%(lineno)d | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = LoggerDetector(
        filename=log_file_path,
        when="midnight",
        backupCount=retention_days,
        maxBytes=max_log_size * 1024 * 1024,
        encoding="utf-8",
    )

    file_handler.setFormatter(log_formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(log_formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    return logger

if configs and hasattr(configs, "log_info"):
    log_config = configs.log_info
    logger = setup_logger(
        log_dir=log_config.get("log_dir", "logs"),
        log_name=log_config.get("log_name", "app"),
        retention_days=log_config.get("retention_days", 7),
        max_log_size=log_config.get("max_log_size", 10),
    )

else:
    logger = setup_logger(log_dir="logs", log_name="app", retention_days=7, max_log_size=10)