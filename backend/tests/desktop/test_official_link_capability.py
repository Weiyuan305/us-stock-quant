import json
from pathlib import Path

from us_stock_quant.application.data_authority_onboarding import REQUIREMENTS
from us_stock_quant.domain.provider_configuration import provider_registry


def test_desktop_opener_allows_every_registry_and_terms_link() -> None:
    project_root = Path(__file__).resolve().parents[3]
    capability = json.loads(
        (project_root / "frontend/src-tauri/capabilities/default.json").read_text()
    )
    opener = next(
        permission
        for permission in capability["permissions"]
        if isinstance(permission, dict) and permission.get("identifier") == "opener:allow-open-url"
    )
    allowed_urls = {item["url"] for item in opener["allow"]}
    required_urls = {
        url
        for provider in provider_registry().values()
        for url in (provider.registration_url, provider.help_url)
    } | {requirement.terms_url for requirement in REQUIREMENTS}

    assert required_urls <= allowed_urls
