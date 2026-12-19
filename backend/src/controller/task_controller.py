import asyncio
import json
from uuid import UUID
from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlmodel import Session
from celery.result import AsyncResult


from backend.db.db import get_session
from backend.src.core.deps import get_current_user
from backend.src.schema.model import User
from backend.src.repositories.user_repositories import UserRepository
from backend.worker.celery_app import celery_app
from backend.worker.tasks.scoring_tasks import score_jobs_for_cv
from backend.worker.tasks.scraping_tasks import scrape_jobs_task
from backend.utils.redis_client import redis_async_client




class ScoreRequest(BaseModel):
    job_ids: list[str]




class ScrapeRequest(BaseModel):
    keyword: str
    location: str = ""
    pages: int = 1
    filter_level: str = ""




router = APIRouter()




@router.post("/score/cv/{cv_id}", status_code=202)
def start_scoring(
    cv_id: str,
    payload: ScoreRequest,
    db: Session = Depends(get_session),
    current_user: User = Depends(get_current_user),
):
    profile = UserRepository(session=db).find_by_id(UUID(cv_id))
    if not profile:
        raise HTTPException(404, "Profile not found")
    if profile.owner_id != current_user.user_id:
        raise HTTPException(403, "Not your profile")
    if not payload.job_ids:
        raise HTTPException(400, "job_ids is empty")


    task = score_jobs_for_cv.delay(cv_id, payload.job_ids)
    return {
        "task_id": task.id,
        "status_url": f"/api/tasks/status/{task.id}",
        "stream_url": f"/api/tasks/stream/{task.id}?channel=score",
        "estimated_seconds": len(payload.job_ids) * 3,
    }




@router.post("/scrape", status_code=202)
def start_scraping(
    payload: ScrapeRequest,
    current_user: User = Depends(get_current_user),
):
    task = scrape_jobs_task.delay(
        owner_id=str(current_user.user_id),
        keyword=payload.keyword,
        location=payload.location,
        pages=payload.pages,
        filter_level=payload.filter_level,
    )
    return {
        "task_id": task.id,
        "status_url": f"/api/tasks/status/{task.id}",
        "stream_url": f"/api/tasks/stream/{task.id}?channel=scrape",
    }




@router.get("/status/{task_id}")
def get_status(task_id: str, _user: User = Depends(get_current_user)):
    res = AsyncResult(task_id, app=celery_app)
    info = res.info
    if isinstance(info, Exception):
        info = {"error": str(info)}
    return {
        "task_id": task_id,
        "state": res.state,
        "info": info,
        "ready": res.ready(),
        "result": res.result if res.ready() and res.successful() else None,
    }




@router.get("/stream/{task_id}")
async def stream(
    task_id: str,
    channel: str = "score",
    _user: User = Depends(get_current_user),
):
    async def event_gen():
        partial = await redis_async_client.get(f"{channel}:partial:{task_id}")
        if partial:
            yield f"event: snapshot\ndata: {partial}\n\n"


        pubsub = redis_async_client.pubsub()
        await pubsub.subscribe(f"{channel}:progress:{task_id}")
        last_hb = asyncio.get_event_loop().time()


        try:
            while True:
                msg = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=5.0
                )
                if msg is None:
                    now = asyncio.get_event_loop().time()
                    if now - last_hb > 15:
                        yield ": heartbeat\n\n"
                        last_hb = now
                    continue


                data = msg["data"]
                yield f"event: progress\ndata: {data}\n\n"


                try:
                    payload = json.loads(data)
                except Exception:
                    payload = {}


                if payload.get("done"):
                    res = AsyncResult(task_id, app=celery_app)
                    final = (
                        res.result
                        if res.ready() and res.successful()
                        else None
                    )
                    yield (
                        f"event: complete\n"
                        f"data: {json.dumps(final, default=str)}\n\n"
                    )
                    break
        finally:
            await pubsub.unsubscribe()
            await pubsub.close()


    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
