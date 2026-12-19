import json
from celery import shared_task
from sqlmodel import Session


from backend.db.db import engine
from backend.utils.redis_client import redis_client
from backend.utils.logger import setup_logger


logger = setup_logger("scraping_tasks")




@shared_task(
    bind=True,
    name="backend.worker.tasks.scraping_tasks.scrape_jobs_task",
    autoretry_for=(ConnectionError, TimeoutError),
    retry_backoff=True,
    max_retries=3,
    rate_limit="10/m",
)
def scrape_jobs_task(
    self,
    owner_id: str,
    keyword: str,
    location: str = "",
    pages: int = 1,
    filter_level: str = "",
) -> dict:
    from backend.src.services.job_service import JobService


    channel = f"scrape:progress:{self.request.id}"
    all_jobs: list[dict] = []


    for page in range(1, pages + 1):
        with Session(engine) as db:
            service = JobService(session=db)
            jobs = service.scrape_and_save_jobs(
                owner_id=owner_id,
                keyword=keyword,
                location=location,
                page=page,
                filter_level=filter_level,
            )


        all_jobs.extend(jobs)
        redis_client.publish(
            channel,
            json.dumps(
                {"page": page, "total_pages": pages, "new_jobs": len(jobs)},
                default=str,
            ),
        )


    redis_client.publish(
        channel, json.dumps({"done": True, "total": len(all_jobs)})
    )
    return {"jobs": all_jobs, "total": len(all_jobs)}
