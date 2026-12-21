"""Request-local SQL attempt and connection acquisition costs for synthetic profiles.

Legacy sql_queries/sql_total_ms and pool_wait_ms retain successful-only semantics.
No statements, values, exception strings or SQLSTATEs enter sample statistics.
"""

import contextvars
import time

REQUEST_STATS = contextvars.ContextVar("benchmark_request_stats", default=None)


def new_stats():
    return {
        "sql_queries": 0,
        "sql_total_ms": 0.0,
        "sql_failed_queries": 0,
        "sql_failed_total_ms": 0.0,
        "sql_attempted_queries": 0,
        "sql_attempted_total_ms": 0.0,
        "pool_wait_ms": 0.0,
        "connection_acquire_ms": 0.0,
        "connection_acquire_attempts": 0,
        "connection_acquire_failures": 0,
        "connection_failed_acquire_ms": 0.0,
        "sql_fingerprints": set(),
    }


def observed_pool(base):
    class ObservedPool(base):
        def _do_get(self):
            started = time.perf_counter()
            succeeded = False
            try:
                connection = super()._do_get()
                succeeded = True
                return connection
            finally:
                stats = REQUEST_STATS.get()
                if stats is not None:
                    duration = (time.perf_counter() - started) * 1000
                    stats["connection_acquire_attempts"] += 1
                    stats["connection_acquire_ms"] += duration
                    if succeeded:
                        stats["pool_wait_ms"] += duration
                    else:
                        stats["connection_acquire_failures"] += 1
                        stats["connection_failed_acquire_ms"] += duration

    return ObservedPool


def install_sql_observers(engine, on_success=None):
    from sqlalchemy import event

    @event.listens_for(engine, "before_cursor_execute")
    def before(connection, cursor, statement, parameters, context, executemany):
        context._benchmark_started = time.perf_counter()
        context._benchmark_finished = False

    def finish(context, succeeded):
        # Driver failures before before_cursor_execute have no timed statement;
        # connection acquisition failures have their own explicit dimensions.
        if context is None or not hasattr(context, "_benchmark_started") or context._benchmark_finished:
            return None
        context._benchmark_finished = True
        duration = (time.perf_counter() - context._benchmark_started) * 1000
        stats = REQUEST_STATS.get()
        if stats is not None:
            stats["sql_attempted_queries"] += 1
            stats["sql_attempted_total_ms"] += duration
            stats["sql_queries" if succeeded else "sql_failed_queries"] += 1
            stats["sql_total_ms" if succeeded else "sql_failed_total_ms"] += duration
        return duration if stats is not None else None

    @event.listens_for(engine, "after_cursor_execute")
    def after(connection, cursor, statement, parameters, context, executemany):
        duration = finish(context, True)
        if duration is not None and on_success is not None:
            on_success(statement, parameters, duration, REQUEST_STATS.get())

    @event.listens_for(engine, "handle_error")
    def error(exception_context):
        finish(exception_context.execution_context, False)
