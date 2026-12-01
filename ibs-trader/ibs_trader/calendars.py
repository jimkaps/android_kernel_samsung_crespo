from functools import lru_cache


@lru_cache(maxsize=None)
def get_calendar(code: str):
    import exchange_calendars as xcals

    return xcals.get_calendar(code)
