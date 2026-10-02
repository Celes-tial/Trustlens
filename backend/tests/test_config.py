"""Settings are centralized, deterministic by default, and never pick a paid provider."""

from __future__ import annotations

import pytest

from sourceroot.config import ConfigError, Settings, load_settings


def test_defaults_are_local_ollama_and_deterministic():
    s = load_settings(env={})
    assert s.llm_backend == "ollama"
    assert s.ollama_base_url == "http://localhost:11434"
    assert s.ollama_model == "qwen3:8b"
    assert s.llm_temperature == 0.0
    assert s.llm_max_attempts == 2


def test_env_overrides_are_read():
    s = load_settings(env={
        "OLLAMA_BASE_URL": "http://box:11434/",
        "OLLAMA_MODEL": "qwen2.5:7b-instruct",
        "OLLAMA_TIMEOUT_S": "30",
        "LLM_MAX_ATTEMPTS": "1",
    })
    assert s.ollama_base_url == "http://box:11434"   # trailing slash stripped
    assert s.ollama_model == "qwen2.5:7b-instruct"
    assert s.ollama_timeout_s == 30.0
    assert s.llm_max_attempts == 1


def test_empty_openai_key_is_irrelevant():
    s = load_settings(env={"OPENAI_API_KEY": ""})
    assert s.llm_backend == "ollama"


def test_unsupported_backend_fails_loudly_and_never_falls_back():
    with pytest.raises(ConfigError, match="not supported"):
        load_settings(env={"LLM_BACKEND": "openai"})


def test_retry_bound_is_enforced():
    with pytest.raises(ConfigError):
        load_settings(env={"LLM_MAX_ATTEMPTS": "10"})


def test_bad_numeric_env_is_a_config_error():
    with pytest.raises(ConfigError, match="OLLAMA_TIMEOUT_S"):
        load_settings(env={"OLLAMA_TIMEOUT_S": "soon"})


# --- retrieval settings -------------------------------------------------------


def test_openalex_defaults_need_no_key():
    s = load_settings(env={})
    assert s.openalex_base_url == "https://api.openalex.org"
    assert s.openalex_api_key is None
    assert s.openalex_mailto is None
    assert s.openalex_timeout_s == 20.0
    assert s.retrieval_per_query_limit == 8
    assert s.retrieval_max_queries == 5


def test_openalex_env_overrides_and_blank_key_stays_none():
    s = load_settings(env={
        "OPENALEX_BASE_URL": "https://alex.test/",
        "OPENALEX_API_KEY": "   ",
        "OPENALEX_MAILTO": "dev@example.org",
        "OPENALEX_TIMEOUT_S": "5",
        "RETRIEVAL_PER_QUERY_LIMIT": "10",
        "RETRIEVAL_MAX_QUERIES": "3",
    })
    assert s.openalex_base_url == "https://alex.test"
    assert s.openalex_api_key is None
    assert s.openalex_mailto == "dev@example.org"
    assert s.openalex_timeout_s == 5.0
    assert s.retrieval_per_query_limit == 10
    assert s.retrieval_max_queries == 3


def test_retrieval_limits_are_bounded():
    with pytest.raises(ConfigError, match="RETRIEVAL_PER_QUERY_LIMIT"):
        load_settings(env={"RETRIEVAL_PER_QUERY_LIMIT": "500"})
    with pytest.raises(ConfigError, match="RETRIEVAL_MAX_QUERIES"):
        load_settings(env={"RETRIEVAL_MAX_QUERIES": "0"})


def test_web_retrieval_defaults_are_local_searxng_and_depth_one():
    s = load_settings(env={})
    assert s.web_search_provider == "searxng"
    assert s.searxng_base_url == "http://localhost:8080"
    assert s.web_search_timeout_s == 20.0
    assert s.web_search_results_per_query == 8
    assert s.web_search_max_queries == 5
    assert s.source_expansion_max_depth == 1
    assert s.source_expansion_max_parents == 3
    assert s.link_discovery_timeout_s == 10.0
    assert s.link_discovery_max_bytes == 512_000


def test_web_retrieval_env_overrides():
    s = load_settings(env={
        "WEB_SEARCH_PROVIDER": "None",
        "SEARXNG_BASE_URL": "http://searx.lan:8888/",
        "WEB_SEARCH_TIMEOUT_S": "4",
        "WEB_SEARCH_RESULTS_PER_QUERY": "12",
        "WEB_SEARCH_MAX_QUERIES": "3",
        "SOURCE_EXPANSION_MAX_DEPTH": "0",
        "SOURCE_EXPANSION_MAX_PARENTS": "5",
        "LINK_DISCOVERY_TIMEOUT_S": "2.5",
        "LINK_DISCOVERY_MAX_BYTES": "100000",
    })
    assert s.web_search_provider == "none"
    assert s.searxng_base_url == "http://searx.lan:8888"
    assert s.web_search_timeout_s == 4.0
    assert s.web_search_results_per_query == 12
    assert s.web_search_max_queries == 3
    assert s.source_expansion_max_depth == 0
    assert s.source_expansion_max_parents == 5
    assert s.link_discovery_timeout_s == 2.5
    assert s.link_discovery_max_bytes == 100_000


def test_paid_web_provider_is_rejected_and_depth_cannot_exceed_one():
    with pytest.raises(ConfigError, match="WEB_SEARCH_PROVIDER"):
        load_settings(env={"WEB_SEARCH_PROVIDER": "bing"})
    with pytest.raises(ConfigError, match="SOURCE_EXPANSION_MAX_DEPTH"):
        load_settings(env={"SOURCE_EXPANSION_MAX_DEPTH": "2"})
    with pytest.raises(ConfigError, match="WEB_SEARCH_RESULTS_PER_QUERY"):
        load_settings(env={"WEB_SEARCH_RESULTS_PER_QUERY": "0"})
    with pytest.raises(ConfigError, match="LINK_DISCOVERY_MAX_BYTES"):
        load_settings(env={"LINK_DISCOVERY_MAX_BYTES": "5"})


def test_acquisition_and_parsing_defaults():
    s = load_settings(env={})
    assert s.fetch_max_document_bytes == 15_728_640          # 15 MB
    assert s.fetch_connect_timeout_s == 10.0
    assert s.fetch_read_timeout_s == 30.0
    assert s.fetch_max_redirects == 4
    assert s.fetch_contact is None
    assert s.blob_dir == "data/blobs"
    assert s.parse_timeout_s == 60.0
    assert s.parse_in_subprocess is True
    assert s.user_agent == "SourceRoot/0.1 academic-capstone"


def test_acquisition_env_overrides_and_user_agent_contact():
    s = load_settings(env={
        "MAX_DOCUMENT_BYTES": "2000000",
        "FETCH_CONNECT_TIMEOUT_S": "3",
        "FETCH_READ_TIMEOUT_S": "9.5",
        "FETCH_MAX_REDIRECTS": "2",
        "FETCH_CONTACT": "team@example.edu",
        "BLOB_DIR": "C:/tmp/blobs",
        "PARSE_TIMEOUT_S": "15",
        "PARSE_IN_SUBPROCESS": "false",
    })
    assert s.fetch_max_document_bytes == 2_000_000
    assert (s.fetch_connect_timeout_s, s.fetch_read_timeout_s) == (3.0, 9.5)
    assert s.fetch_max_redirects == 2
    assert s.user_agent == "SourceRoot/0.1 academic-capstone (+team@example.edu)"
    assert s.blob_dir == "C:/tmp/blobs"
    assert s.parse_timeout_s == 15.0
    assert s.parse_in_subprocess is False
    # Contact falls back to the OpenAlex mailto when FETCH_CONTACT is unset.
    assert load_settings(env={"OPENALEX_MAILTO": "me@example.org"}).fetch_contact == "me@example.org"


def test_crossref_defaults_and_bounds():
    s = load_settings(env={})
    assert s.crossref_base_url == "https://api.crossref.org"
    assert s.crossref_timeout_s == 20.0
    assert s.crossref_max_results == 20
    assert s.crossref_contact_email is None
    overridden = load_settings(env={
        "CROSSREF_BASE_URL": "https://crossref.test/",
        "CROSSREF_TIMEOUT": "8",
        "CROSSREF_MAX_RESULTS": "5",
        "CROSSREF_CONTACT_EMAIL": "dev@example.org",
    })
    assert overridden.crossref_base_url == "https://crossref.test"
    assert overridden.crossref_timeout_s == 8.0
    assert overridden.crossref_max_results == 5
    assert overridden.crossref_contact_email == "dev@example.org"
    assert load_settings(env={"CROSSREF_CONTACT_EMAIL": "  "}).crossref_contact_email is None
    with pytest.raises(ConfigError, match="CROSSREF_TIMEOUT"):
        load_settings(env={"CROSSREF_TIMEOUT": "0"})
    with pytest.raises(ConfigError, match="CROSSREF_MAX_RESULTS"):
        load_settings(env={"CROSSREF_MAX_RESULTS": "500"})


def test_video_limits_default_and_reject_extremes():
    s = load_settings(env={})
    assert s.video_max_bytes == 52_428_800
    assert s.video_max_duration_s == 180.0
    assert s.video_max_keyframes == 5
    assert s.video_probe_timeout_s == 15.0
    assert s.video_frame_timeout_s == 20.0
    overridden = load_settings(env={
        "VIDEO_MAX_BYTES": "8000000",
        "VIDEO_MAX_DURATION_S": "30",
        "VIDEO_MAX_KEYFRAMES": "3",
        "VIDEO_PROBE_TIMEOUT_S": "5",
        "VIDEO_FRAME_TIMEOUT_S": "8",
    })
    assert overridden.video_max_bytes == 8_000_000
    assert overridden.video_max_duration_s == 30.0
    assert overridden.video_max_keyframes == 3
    with pytest.raises(ConfigError, match="VIDEO_MAX_BYTES"):
        load_settings(env={"VIDEO_MAX_BYTES": "10"})
    with pytest.raises(ConfigError, match="VIDEO_MAX_KEYFRAMES"):
        load_settings(env={"VIDEO_MAX_KEYFRAMES": "20"})


def test_acquisition_bounds_are_enforced():
    with pytest.raises(ConfigError, match="MAX_DOCUMENT_BYTES"):
        load_settings(env={"MAX_DOCUMENT_BYTES": "999"})
    with pytest.raises(ConfigError, match="FETCH_MAX_REDIRECTS"):
        load_settings(env={"FETCH_MAX_REDIRECTS": "6"})
    with pytest.raises(ConfigError, match="PARSE_TIMEOUT_S"):
        load_settings(env={"PARSE_TIMEOUT_S": "0"})
    with pytest.raises(ConfigError, match="PARSE_IN_SUBPROCESS"):
        load_settings(env={"PARSE_IN_SUBPROCESS": "maybe"})


@pytest.mark.parametrize("model,expected", [
    ("qwen3:8b", True), ("qwen2.5:7b-instruct", False), ("deepseek-r1:7b", True),
])
def test_thinking_is_disabled_only_for_thinking_models(model, expected):
    assert Settings(ollama_model=model).disable_thinking is expected
