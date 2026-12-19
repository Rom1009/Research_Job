from celery import Celery 
from celery.schedules import crontab
from backend.utils.config import settings

celery_app = Celery(
    "research_job",
    broker = settings.REDIS_URL,
    backend = settings.REDIS_URL,
    include = [
        "backend.worker.tasks.cv_tasks",
        "backend.worker.tasks.scoring_tasks",
        "backend.worker.tasks.scraping_tasks"
    ]
)

celery_app.conf.update(
    task_serializer = "json",
    result_serializer = "json",
    accept_content = ["json"],
    timezone = "Asia/Ho_Chi_Minh",
    enable_utc = True,
    task_track_started = True,
    task_time_limit = 600,
    task_soft_time_limit = 540,
    task_acks_late = True,
    worker_prefetch_multiplier = 1,
    task_reject_on_worker_lost = True,
    result_expires = 60 * 60 * 24,
    broker_connection_retry_on_startup = True,
    task_routes = {
        "backend.worker.tasks.cv_tasks.*": {"queue": "default"},
        "backend.worker.tasks.scoring_tasks.*": {"queue": "llm"},
        "backend.worker.tasks.scraping_tasks.*": {"queue": "scraping"}
    },
    beat_schedule = {
        "rescore-pending-hour;y":{
            "task": "backend.worker.tasks.scoring_tasks.rescore_pending_jobs",
            "schedule": crontab(minute = 0)
        }
    }
)

if __name__ == "__main__":
    celery_app.start()