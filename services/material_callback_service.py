# -*-coding : utf-8 -*-
# @Author   : zhangtao
# @FileName : material_callback_service.py
# @Desc     : 
# @Time     : 2026/11/27 10:40
# @Software : PyCharm

from datetime import datetime, timezone, timedelta
from sqlalchemy import select
from core.LoggerDetector import logger

def is_success(value):
    # 兼容旧 SQLite TEXT 列，绝不能使用 bool("0")。
    return str(value).strip().lower() in ("1", "true")


from core.db import get_database_pool, orm_session
from models.material_callback_model import MaterialCallbackModel as Callback

class MaterialCallbackService:
    def __init__(self, config):
        self.config = config
        self.pool = get_database_pool(config.application_db_path)

    def initialize(self):
        with orm_session(self.pool, immediate=True) as session:
            Callback.__table__.create(session.connection(), checkfirst=True)

    def enqueue(self, category, material, version, success):
        if not is_success(success):
            logger.warning(f"阻止失败素材回调 category_id={category} material_id={material}")
            return
        with orm_session(self.pool, immediate=True) as session:
            row = session.get(Callback, (category, material))
            if row and row.version == version and is_success(row.success):
                return
            if row is None:
                row = Callback(category_id = category, material_id = material)
                session.add(row)

            row.version, row.success, row.status = version, int(success), 'pending'
            row.attempts, row.next_attempt, row.error = 0, '', ''

    def flush(self, api, allowed):
        now = datetime.now(timezone.utc).isoformat()
        with orm_session(self.pool) as session:
            pending = [(r.category_id, r.material_id) for r in session.scalars(
                select(Callback)
                .where(
                    Callback.status == 'pending',
                    Callback.next_attempt <= now,
                )
            )]

        for key in pending:
            if not allowed():
                break

            with orm_session(self.pool, immediate=True) as session:
                row = session.get(Callback, key)
                if row.status != 'pending':
                    continue

                if not is_success(row.success):
                    row.status = 'blocked'
                    row.error = '历史失败回调已拦截，等待全部附件重新入库'
                    logger.warning(f"拦截历史失败回调 category_id={row.category_id} material_id={row.material_id}")
                    continue
                row.attempts += 1
                logger.info(f"发送入库成功回调 category_id={row.category_id} material_id={row.material_id} attempt={row.attempts}")
                try:
                    api.callback(
                        {
                            'category_id': row.category_id,
                            'material_id': row.material_id,
                            'success': True
                        }
                    )

                    row.status, row.error = 'sent', ''
                    logger.info(f"入库成功回调已确认 category_id={row.category_id} material_id={row.material_id}")
                except Exception as exc:
                    row.error = str(exc)[:2000]
                    delay = min(3600, self.config.material_callback_retry_seconds * 2 ** min(row.attempts - 1, 6))
                    row.next_attempt = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
                    logger.warning(f"回调失败等待重试 category_id={row.category_id} material_id={row.material_id} next_attempt={row.next_attempt} error_type={type(exc).__name__}")
