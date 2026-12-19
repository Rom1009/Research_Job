from backend.src.core.base_module import BaseModule
from backend.src.controller.task_controller import router

class TaskModule(BaseModule):
    prefix = "/tasks"
    tags = ["Tasks"]

    def setup_router(self):
        self.router = router