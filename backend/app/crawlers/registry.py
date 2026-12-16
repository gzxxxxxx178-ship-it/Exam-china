import httpx

from app.crawlers.base import SourceAdapter
from app.crawlers.national_exam import NationalCivilServiceAdapter
from app.crawlers.official_jobs import FEEDS, OfficialJobs
from app.crawlers.state_grid import StateGridAdapter


def create_adapter(adapter_key: str, client: httpx.AsyncClient) -> SourceAdapter:
    if adapter_key in FEEDS:
        return OfficialJobs(client, adapter_key)
    adapters = {
        "national_exam": NationalCivilServiceAdapter,
        "state_grid": StateGridAdapter,
    }
    try:
        adapter_class = adapters[adapter_key]
    except KeyError as exc:
        raise ValueError(f"尚未实现采集适配器: {adapter_key}") from exc
    return adapter_class(client)
