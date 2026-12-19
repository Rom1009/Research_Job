import json
from celery import shared_task
from sqlmodel import Session
from backend.db.db import engine
from backend.utils.redis_client import redis_client
from backend.utils.logger import setup_logger

logger = setup_logger("cv_tasks")

@shared_task(
    bind = True,
    name = "backend.worker.tasks.cv_tasks.parse_cv_task",
    autoretry_for = (ConnectionError, TimeoutError),
    retry_backoff = True,
    max_retries = 3 
)
def parse_cv_task(self, cv_id: int, file_path: str) -> dict:
    from backend.src.services.user_service import UserService


    channel = f"cv:progress:{self.request.id}"
    logger.info(f"[parse_cv_task] start cv_id={cv_id}")


    redis_client.publish(
        channel, json.dumps({"stage": "parsing", "progress": 10})
    )


    with Session(engine) as db:
        service = UserService(session=db)
        redis_client.publish(
            channel, json.dumps({"stage": "extracting", "progress": 50})
        )
        result = service.parse_and_save_cv(cv_id, file_path)


    redis_client.publish(
        channel,
        json.dumps({"stage": "done", "progress": 100, "result": result}),
    )
    return result
