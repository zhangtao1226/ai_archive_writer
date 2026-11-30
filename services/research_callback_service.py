"""正文和任务完成状态提交后通知业务服务。"""
import requests
from core.LoggerDetector import logger


def notify_research_completed(config, task_id, status="completed"):
    if status not in ("completed", "failed"):
        raise ValueError("不支持的编研回调状态")
    url = config.research_callback_url.strip()
    if not url:
        logger.warning(f"编研完成回调未配置，跳过 task_id={task_id} status={status}")
        return False
    try:
        if url.startswith('/'):
            url = config.material_api_base_url.rstrip('/') + url
        logger.info(f"编研完成回调开始 task_id={task_id} status={status}")
        with requests.post(
            url,
            json={"taskid": task_id, "status": status},
            headers={'X-API-Key': getattr(config, 'material_api_key', 'erren_lantai_2026')},
            timeout=config.research_callback_timeout_seconds,
            allow_redirects=False
        ) as response:
            response.raise_for_status()
            if 300 <= response.status_code < 400:
                raise ValueError('回调返回重定向')
            if response.content:
                body = response.json()
                if isinstance(body, dict) and (body.get('success') is False or
                        ('code' in body and body['code'] not in (0, 200, '0', '200'))):
                    raise ValueError('回调业务响应失败')
        logger.info(f"编研完成回调成功 task_id={task_id} status={status}")
        return True
    except Exception as exc:
        # 通知失败不改变已持久化的生成结果和完成状态。
        logger.error(f"编研完成回调失败 task_id={task_id} status={status} error_type={type(exc).__name__}")
        return False
