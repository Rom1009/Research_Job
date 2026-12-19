import json 
from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from sqlmodel import Session

from backend.db.db import engine
from backend.utils.redis_client import redis_client
from backend.utils.logger import setup_logger

logger = setup_logger("scoring_tasks")

def _cache_key(cv_id: str, job_id: str) -> str:
    return f"score:{cv_id}:{job_id}"




@shared_task(
    bind=True,
    name="backend.worker.tasks.scoring_tasks.score_job_task",
    autoretry_for=(ConnectionError, TimeoutError),
    retry_backoff=True,
    retry_backoff_max=60,
    retry_jitter=True,
    max_retries=5,
    rate_limit="30/m",
)
def score_job_task(self, cv_id: str, job_id: str) -> dict:
    from backend.src.services.score_service import ScoreService


    key = _cache_key(cv_id, job_id)
    if cached := redis_client.get(key):
        return json.loads(cached)


    try:
        with Session(engine) as db:
            service = ScoreService(session=db)
            result = service.score_cv_vs_job(cv_id, job_id)
    except SoftTimeLimitExceeded:
        raise self.retry(countdown=30)


    redis_client.setex(key, 60 * 60 * 24 * 7, json.dumps(result, default=str))
    return result




@shared_task(
    bind=True, name="backend.worker.tasks.scoring_tasks.score_jobs_for_cv"
)
def score_jobs_for_cv(self, cv_id: str, job_ids: list[str]) -> dict:
    from backend.src.services.score_service import ScoreService


    total = len(job_ids)
    results: list[dict] = []
    channel = f"score:progress:{self.request.id}"
    partial_key = f"score:partial:{self.request.id}"


    for idx, job_id in enumerate(job_ids, 1):
        key = _cache_key(cv_id, job_id)
        if cached := redis_client.get(key):
            r = json.loads(cached)
        else:
            with Session(engine) as db:
                service = ScoreService(session=db)
                r = service.score_cv_vs_job(cv_id, job_id)
            redis_client.setex(
                key, 60 * 60 * 24 * 7, json.dumps(r, default=str)
            )


        results.append(r)
        self.update_state(
            state="PROGRESS",
            meta={"current": idx, "total": total, "latest": r},
        )
        redis_client.publish(
            channel,
            json.dumps(
                {"current": idx, "total": total, "job": r}, default=str
            ),
        )
        redis_client.setex(
            partial_key,
            3600,
            json.dumps(
                {"current": idx, "total": total, "results": results},
                default=str,
            ),
        )


    redis_client.publish(channel, json.dumps({"done": True, "total": total}))
    return {"results": results, "total": total}




@shared_task(name="backend.worker.tasks.scoring_tasks.rescore_pending_jobs")
def rescore_pending_jobs() -> int:
    logger.info("cron: rescore_pending_jobs")
    return 0
