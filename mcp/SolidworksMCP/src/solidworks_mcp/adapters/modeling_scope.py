"""Task-local SolidWorks command and sketch batch boundaries."""
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar

current_batch = ContextVar("solidworks_modeling_batch", default=None)
drawing_entities = ContextVar("solidworks_sketch_entities", default=False)
profile_before = ContextVar("solidworks_profile_before", default=None)


class ModelingBatch:
    def __init__(self, stack):
        self.stack = stack
        self.adapters = {}

    def enable(self, adapter):
        if id(adapter) in self.adapters:
            return
        app = adapter.swApp
        if app is None:
            return
        previous = adapter._attempt(lambda: app.CommandInProgress, default=None)
        if previous is None:
            return
        if not previous:
            self.stack.callback(setattr, app, "CommandInProgress", previous)
            app.CommandInProgress = True
        self.adapters[id(adapter)] = adapter


@contextmanager
def modeling_batch():
    if current_batch.get() is not None:
        yield
        return
    with ExitStack() as stack:
        scope = ModelingBatch(stack)
        token = current_batch.set(scope)
        try:
            yield
        except BaseException:
            for adapter in scope.adapters.values():
                adapter._part_snapshot = None
            raise
        finally:
            current_batch.reset(token)
