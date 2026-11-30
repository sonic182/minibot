import logging
import tomllib
from pathlib import Path

import pytest
import tomlkit

from minibot.adapters.config.configurator import _set_value
from minibot.adapters.config.loader import load_settings
from minibot.adapters.config.schema import DecisionConfig, MemoryConfig, RagToolConfig, Settings, SkillsToolConfig
from minibot.adapters.container.app_container import AppContainer


@pytest.mark.parametrize(
    ("value", "expected"),
    [("off", "off"), ("brief", "brief"), ("full", "full")],
)
def test_memory_notify_compaction_updates_modes(value: str, expected: str) -> None:
    assert MemoryConfig(notify_compaction_updates=value).notify_compaction_updates == expected  # type: ignore[arg-type]


@pytest.mark.parametrize("value", ["loud", True, False])
def test_memory_notify_compaction_updates_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError, match="notify_compaction_updates") as excinfo:
        MemoryConfig(notify_compaction_updates=value)  # type: ignore[arg-type]

    assert "'off', 'brief' or 'full'" in str(excinfo.value)


def test_load_settings_from_file(tmp_path: Path) -> None:
    config_file = tmp_path / "bot.toml"
    config_file.write_text(
        """
[runtime]
log_level = "DEBUG"
agent_timeout_seconds = 180

[llm]
provider = "openai"
api_key = "secret"
http2 = true
request_timeout_seconds = 50
sock_connect_timeout_seconds = 12
sock_read_timeout_seconds = 50
retry_attempts = 4
retry_delay_seconds = 2.0
main_responses_state_mode = "full_messages"
agent_responses_state_mode = "previous_response_id"
prompt_cache_enabled = false
prompt_cache_retention = "24h"

[llm.openrouter]
models = ["anthropic/claude-3.5-sonnet", "gryphe/mythomax-l2-13b"]
plugins = [{ id = "file-parser", pdf = { engine = "pdf-text" } }]

[llm.openrouter.provider]
order = ["anthropic", "openai"]
allow_fallbacks = true
data_collection = "deny"
provider_extra = { custom_hint = "value" }

[llm.xai]
web_search_enabled = true
x_search_enabled = true

[llm.xai.web_search]
allowed_domains = ["x.ai"]
excluded_domains = ["example.com"]
enable_image_understanding = true

[llm.xai.x_search]
allowed_x_handles = ["xai"]
excluded_x_handles = ["spam_account"]
from_date = "2026-03-01T00:00:00+00:00"
to_date = "2026-03-10T00:00:00+00:00"
enable_image_understanding = true
enable_video_understanding = true

[channels.telegram]
bot_token = "token"

[memory]
context_ratio_before_compact = 0.9

[tools.skills]
preload_catalog = true
"""
    )

    settings = load_settings(config_file)
    assert settings.runtime.log_level == "DEBUG"
    assert settings.runtime.agent_timeout_seconds == 180
    assert settings.llm.api_key == "secret"
    assert settings.llm.http2 is True
    assert settings.llm.request_timeout_seconds == 50
    assert settings.llm.sock_connect_timeout_seconds == 12
    assert settings.llm.sock_read_timeout_seconds == 50
    assert settings.llm.retry_attempts == 4
    assert settings.llm.retry_delay_seconds == 2.0
    assert settings.llm.main_responses_state_mode == "full_messages"
    assert settings.llm.agent_responses_state_mode == "previous_response_id"
    assert settings.llm.prompt_cache_enabled is False
    assert settings.llm.prompt_cache_retention == "24h"
    assert settings.llm.openrouter.models == ["anthropic/claude-3.5-sonnet", "gryphe/mythomax-l2-13b"]
    assert settings.llm.openrouter.plugins == [{"id": "file-parser", "pdf": {"engine": "pdf-text"}}]
    assert settings.llm.openrouter.provider is not None
    assert settings.llm.openrouter.provider.order == ["anthropic", "openai"]
    assert settings.llm.openrouter.provider.provider_extra["custom_hint"] == "value"
    assert settings.llm.xai.web_search_enabled is True
    assert settings.llm.xai.x_search_enabled is True
    assert settings.llm.xai.web_search.allowed_domains == ["x.ai"]
    assert settings.llm.xai.web_search.excluded_domains == ["example.com"]
    assert settings.llm.xai.web_search.enable_image_understanding is True
    assert settings.llm.xai.x_search.allowed_x_handles == ["xai"]
    assert settings.llm.xai.x_search.excluded_x_handles == ["spam_account"]
    assert settings.llm.xai.x_search.from_date == "2026-03-01T00:00:00+00:00"
    assert settings.llm.xai.x_search.to_date == "2026-03-10T00:00:00+00:00"
    assert settings.llm.xai.x_search.enable_image_understanding is True
    assert settings.llm.xai.x_search.enable_video_understanding is True
    assert settings.channels.telegram.bot_token == "token"
    assert settings.memory.context_ratio_before_compact == 0.9
    assert settings.tools.browser.output_dir == "./data/files/browser"
    assert settings.tools.skills.preload_catalog is True


def test_load_settings_expands_environment_variables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIBOT_CONFIG_TEST_TOKEN", "secret-${MINIBOT_CONFIG_TEST_RECURSIVE}")
    monkeypatch.setenv("MINIBOT_CONFIG_TEST_RECURSIVE", "must-not-expand")
    monkeypatch.setenv("MINIBOT_CONFIG_TEST_TIMEOUT", "180")
    monkeypatch.setenv("MINIBOT_CONFIG_TEST_CHAT_ID", "123")
    monkeypatch.setenv("MINIBOT_CONFIG_TEST_BYTES", "5MB")
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        """
[runtime]
agent_timeout_seconds = "${MINIBOT_CONFIG_TEST_TIMEOUT}"

[llm]
system_prompt = "$${LITERAL}"

[providers.openai]
api_key = "${MINIBOT_CONFIG_TEST_TOKEN}"

[providers.openai.headers]
Authorization = "Bearer ${MINIBOT_CONFIG_TEST_TOKEN}"

[channels.telegram]
bot_token = "${MINIBOT_CONFIG_TEST_TOKEN}"
allowed_chat_ids = ["${MINIBOT_CONFIG_TEST_CHAT_ID}"]

[extensions.config.example]
items = ["${MINIBOT_CONFIG_TEST_TOKEN}"]

[tools.http_client]
max_bytes = "${MINIBOT_CONFIG_TEST_BYTES}"
""",
        encoding="utf-8",
    )

    settings = load_settings(config_file)

    assert settings.runtime.agent_timeout_seconds == 180
    assert settings.llm.system_prompt == "${LITERAL}"
    assert settings.providers["openai"].api_key == "secret-${MINIBOT_CONFIG_TEST_RECURSIVE}"
    assert settings.providers["openai"].headers["Authorization"] == "Bearer secret-${MINIBOT_CONFIG_TEST_RECURSIVE}"
    assert settings.channels.telegram.bot_token == "secret-${MINIBOT_CONFIG_TEST_RECURSIVE}"
    assert settings.channels.telegram.allowed_chat_ids == [123]
    assert settings.extensions.config["example"]["items"] == ["secret-${MINIBOT_CONFIG_TEST_RECURSIVE}"]
    assert settings.tools.http_client.max_bytes == 5_000_000


def test_load_settings_rejects_missing_environment_variable_in_disabled_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MINIBOT_CONFIG_TEST_MISSING", raising=False)
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        """
[tools.http_client]
enabled = false
spill_subdir = "${MINIBOT_CONFIG_TEST_MISSING}"
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="MINIBOT_CONFIG_TEST_MISSING.*tools.http_client.spill_subdir"):
        load_settings(config_file)


def test_configurator_preserves_existing_environment_references(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIBOT_CONFIG_TEST_TOKEN", "secret")
    monkeypatch.setenv("MINIBOT_CONFIG_TEST_BASE_URL", "https://api.example.test")
    monkeypatch.setenv("MINIBOT_CONFIG_TEST_CHAT_ID", "123")
    document = tomlkit.parse(
        """
[providers.openai]
api_key = "${MINIBOT_CONFIG_TEST_TOKEN}"
base_url = "${MINIBOT_CONFIG_TEST_BASE_URL}/v1"

[channels.telegram]
allowed_chat_ids = ["${MINIBOT_CONFIG_TEST_CHAT_ID}", 42]
"""
    )

    _set_value(document, ("providers", "openai", "api_key"), "secret")
    _set_value(document, ("providers", "openai", "base_url"), "https://api.example.test/v1")
    _set_value(document, ("channels", "telegram", "allowed_chat_ids"), [123, 7])

    raw_config = tomllib.loads(tomlkit.dumps(document))
    assert raw_config["providers"]["openai"]["api_key"] == "${MINIBOT_CONFIG_TEST_TOKEN}"
    assert raw_config["providers"]["openai"]["base_url"] == "${MINIBOT_CONFIG_TEST_BASE_URL}/v1"
    assert raw_config["channels"]["telegram"]["allowed_chat_ids"] == ["${MINIBOT_CONFIG_TEST_CHAT_ID}", 7]


def test_configurator_writes_new_environment_references_literally(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIBOT_CONFIG_TEST_NEW_TOKEN", "new-secret")
    document = tomlkit.parse(
        """
[providers.openai]
api_key = ""
"""
    )

    _set_value(document, ("providers", "openai", "api_key"), "${MINIBOT_CONFIG_TEST_NEW_TOKEN}")

    raw_config = tomllib.loads(tomlkit.dumps(document))
    assert raw_config["providers"]["openai"]["api_key"] == "${MINIBOT_CONFIG_TEST_NEW_TOKEN}"
    assert Settings.from_dict(raw_config).providers["openai"].api_key == "new-secret"


def test_skills_preload_catalog_defaults_true() -> None:
    # A catalog the model never sees is a set of skills it never uses: without the preload the prompt
    # only says "call list_skills", while the specialist roster is already in the prompt.
    assert SkillsToolConfig().preload_catalog is True


def test_rag_rerank_defaults() -> None:
    config = RagToolConfig()

    assert config.chunk_size_tokens == 96
    assert config.chunk_overlap_tokens == 20
    assert config.embedding.max_sequence_tokens == 128
    assert config.truncate_result_tokens is False
    assert config.max_result_tokens == 1500
    assert config.rerank.enabled is False
    assert config.rerank.model == "cross-encoder/ms-marco-MiniLM-L2-v2"
    assert config.rerank.candidate_limit == 50
    assert config.rerank.max_results == 7


def test_load_settings_accepts_human_readable_byte_sizes(tmp_path: Path) -> None:
    config_file = tmp_path / "bot.toml"
    config_file.write_text(
        """
[llm]
provider = "openai"
api_key = "secret"

[channels.telegram]
bot_token = "token"
max_photo_bytes = "5MB"
max_document_bytes = "10MB"
max_total_media_bytes = "12MB"

[tools.http_client]
enabled = true
max_bytes = "16KB"
spill_to_managed_file = true
spill_after_chars = 17000
spill_preview_chars = 500
max_spill_bytes = "5MB"
spill_subdir = "http/spills"

[tools.python_exec]
max_output_bytes = "64KB"
max_code_bytes = "32KB"
artifacts_max_file_bytes = "5MB"
artifacts_max_total_bytes = "20MB"

[tools.bash]
enabled = true
max_output_bytes = "128KB"

[tools.apply_patch]
enabled = true
max_patch_bytes = "256KB"

[tools.file_storage]
enabled = true
root_dir = "./data/files"
max_write_bytes = "80KB"
allow_outside_root = true
save_incoming_uploads = true
uploads_subdir = "uploads"
incoming_temp_subdir = "uploads/temp"

[tools.grep]
enabled = true
max_matches = 123
max_file_size_bytes = "2MB"
"""
    )

    settings = load_settings(config_file)
    assert settings.channels.telegram.max_photo_bytes == 5_000_000
    assert settings.channels.telegram.max_document_bytes == 10_000_000
    assert settings.channels.telegram.max_total_media_bytes == 12_000_000
    assert settings.tools.http_client.max_bytes == 16_000
    assert settings.tools.http_client.spill_to_managed_file is True
    assert settings.tools.http_client.spill_after_chars == 17_000
    assert settings.tools.http_client.spill_preview_chars == 500
    assert settings.tools.http_client.max_spill_bytes == 5_000_000
    assert settings.tools.http_client.spill_subdir == "http/spills"
    assert settings.tools.python_exec.max_output_bytes == 64_000
    assert settings.tools.python_exec.max_code_bytes == 32_000
    assert settings.tools.python_exec.artifacts_max_file_bytes == 5_000_000
    assert settings.tools.python_exec.artifacts_max_total_bytes == 20_000_000
    assert settings.tools.bash.enabled is True
    assert settings.tools.bash.max_output_bytes == 128_000
    assert settings.tools.apply_patch.enabled is True
    assert settings.tools.apply_patch.max_patch_bytes == 256_000
    assert settings.tools.file_storage.enabled is True
    assert settings.tools.file_storage.root_dir == "./data/files"
    assert settings.tools.file_storage.max_write_bytes == 80_000
    assert settings.tools.file_storage.allow_outside_root is True
    assert settings.tools.file_storage.save_incoming_uploads is True
    assert settings.tools.file_storage.uploads_subdir == "uploads"
    assert settings.tools.file_storage.incoming_temp_subdir == "uploads/temp"
    assert settings.tools.grep.enabled is True
    assert settings.tools.grep.max_matches == 123
    assert settings.tools.grep.max_file_size_bytes == 2_000_000


def test_load_settings_rejects_invalid_byte_size(tmp_path: Path) -> None:
    config_file = tmp_path / "bot.toml"
    config_file.write_text(
        """
[llm]
provider = "openai"
api_key = "secret"

[channels.telegram]
bot_token = "token"
max_photo_bytes = "nope"
"""
    )

    with pytest.raises(ValueError):
        load_settings(config_file)


def test_load_settings_audio_transcription_config(tmp_path: Path) -> None:
    config_file = tmp_path / "bot.toml"
    config_file.write_text(
        """
[llm]
provider = "openai"
api_key = "secret"

[channels.telegram]
bot_token = "token"

[tools.audio_transcription]
enabled = true
model = "medium"
device = "cpu"
compute_type = "int8_float16"
beam_size = 7
vad_filter = false
auto_transcribe_short_incoming = true
auto_transcribe_max_duration_seconds = 30
"""
    )

    settings = load_settings(config_file)
    assert settings.tools.audio_transcription.enabled is True
    assert settings.tools.audio_transcription.model == "medium"
    assert settings.tools.audio_transcription.device == "cpu"
    assert settings.tools.audio_transcription.compute_type == "int8_float16"
    assert settings.tools.audio_transcription.beam_size == 7
    assert settings.tools.audio_transcription.vad_filter is False
    assert settings.tools.audio_transcription.auto_transcribe_short_incoming is True
    assert settings.tools.audio_transcription.auto_transcribe_max_duration_seconds == 30


def test_load_settings_rag_rerank_config(tmp_path: Path) -> None:
    config_file = tmp_path / "bot.toml"
    config_file.write_text(
        """
[llm]
provider = "openai"
api_key = "secret"

[channels.telegram]
bot_token = "token"

[tools.rag]
enabled = true
search_limit = 5
chunk_size_tokens = 200
chunk_overlap_tokens = 30
truncate_result_tokens = true
max_result_tokens = 1200

[tools.rag.embedding]
model = "sentence-transformers/custom"
max_sequence_tokens = 256

[tools.rag.rerank]
enabled = true
model = "cross-encoder/custom"
candidate_limit = 20
max_results = 6
"""
    )

    settings = load_settings(config_file)
    assert settings.tools.rag.enabled is True
    assert settings.tools.rag.search_limit == 5
    assert settings.tools.rag.chunk_size_tokens == 200
    assert settings.tools.rag.chunk_overlap_tokens == 30
    assert settings.tools.rag.truncate_result_tokens is True
    assert settings.tools.rag.max_result_tokens == 1200
    assert settings.tools.rag.embedding.model == "sentence-transformers/custom"
    assert settings.tools.rag.embedding.max_sequence_tokens == 256
    assert settings.tools.rag.rerank.enabled is True
    assert settings.tools.rag.rerank.model == "cross-encoder/custom"
    assert settings.tools.rag.rerank.candidate_limit == 20
    assert settings.tools.rag.rerank.max_results == 6


def test_load_settings_rejects_old_rag_character_keys(tmp_path: Path) -> None:
    config_file = tmp_path / "bot.toml"
    config_file.write_text(
        """
[tools.rag]
chunk_size = 800
chunk_overlap = 120
truncate_result_chars = true
max_result_chars = 6000
"""
    )

    with pytest.raises(ValueError):
        load_settings(config_file)


def test_app_container_rejects_rag_chunk_size_over_embedding_max() -> None:
    settings = Settings()
    settings.tools.rag.enabled = True
    settings.tools.rag.chunk_size_tokens = 300
    settings.tools.rag.embedding.max_sequence_tokens = 256

    with pytest.raises(ValueError, match="chunk_size_tokens"):
        AppContainer._validate_rag_token_config(settings, logger=logging.getLogger("test"))


def test_app_container_rejects_rag_overlap_not_less_than_chunk_size() -> None:
    settings = Settings()
    settings.tools.rag.enabled = True
    settings.tools.rag.chunk_size_tokens = 40
    settings.tools.rag.chunk_overlap_tokens = 40

    with pytest.raises(ValueError, match="chunk_overlap_tokens"):
        AppContainer._validate_rag_token_config(settings, logger=logging.getLogger("test"))


def test_load_settings_rejects_invalid_xai_limits(tmp_path: Path) -> None:
    config_file = tmp_path / "bot.toml"
    config_file.write_text(
        """
[llm]
provider = "openai_responses"
api_key = "secret"

[llm.xai]
web_search_enabled = true

[llm.xai.web_search]
allowed_domains = ["a.com", "b.com", "c.com", "d.com", "e.com", "f.com"]

[channels.telegram]
bot_token = "token"
"""
    )

    with pytest.raises(ValueError):
        load_settings(config_file)


def test_unknown_channel_sections_reach_the_owning_extension_verbatim(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        """
[channels.telegram]
bot_token = "token"

[channels.slack]
app_token = "xapp-1"
allowed_workspaces = ["acme"]
""",
        encoding="utf-8",
    )

    settings = load_settings(config_file)

    assert settings.channels.telegram.bot_token == "token"
    assert settings.channels.section("slack") == {"app_token": "xapp-1", "allowed_workspaces": ["acme"]}
    assert settings.channels.section("nope") == {}


def test_load_settings_rejects_directory_for_explicit_path(tmp_path: Path) -> None:
    config_dir = tmp_path / "config.toml"
    config_dir.mkdir()

    with pytest.raises(ValueError, match="config path must be a file"):
        load_settings(config_dir)


def test_decision_config_is_off_by_default_and_requires_a_key_when_enabled() -> None:
    assert Settings().decision.enabled is False
    with pytest.raises(ValueError, match="api_key is required"):
        DecisionConfig(enabled=True)
    assert DecisionConfig(enabled=True, api_key="${secret:openrouter_api_key}").enabled is True


@pytest.mark.parametrize(
    ("data", "name"),
    [
        ({"tools": {"approval": {"require_approval": ["filesystem"]}}}, "filesystem"),
        ({"orchestration": {"main_agent": {"tools_deny": [" filesystem "]}}}, "filesystem"),
        ({"tools": {"approval": {"require_approval": ["memory"]}}}, "memory"),
        ({"orchestration": {"main_agent": {"tools_deny": [" memory "]}}}, "memory"),
        ({"tools": {"approval": {"require_approval": ["graph"]}}}, "graph"),
        ({"orchestration": {"main_agent": {"tools_allow": ["schedule"]}}}, "schedule"),
    ],
)
def test_removed_tool_names_are_rejected(data: dict, name: str) -> None:
    with pytest.raises(ValueError, match=f"'{name}' tool was removed"):
        Settings.from_dict(data)


def test_configurator_keeps_http_client_credentials_when_toggling_the_tool() -> None:
    document = tomlkit.parse(
        """
[tools.http_client]
enabled = false

[[tools.http_client.credentials]]
origin = "https://api.github.com"
headers = { Authorization = "Bearer ${secret:github}" }
"""
    )

    _set_value(document, ("tools", "http_client", "enabled"), True)

    raw_config = tomllib.loads(tomlkit.dumps(document))
    credential = raw_config["tools"]["http_client"]["credentials"][0]
    assert credential == {"origin": "https://api.github.com", "headers": {"Authorization": "Bearer ${secret:github}"}}
    assert Settings.from_dict(raw_config).tools.http_client.enabled is True


@pytest.mark.parametrize(
    ("credentials", "error"),
    [
        ([{"origin": "https://api.github.com/repos", "headers": {"Authorization": "x"}}], "no path"),
        ([{"origin": "https://user@api.github.com", "headers": {"Authorization": "x"}}], "no path"),
        ([{"origin": "ftp://api.github.com", "headers": {"Authorization": "x"}}], "no path"),
        ([{"origin": "https://*.github.com", "headers": {"Authorization": "x"}}], "no path"),
        ([{"origin": "http://api.github.com", "headers": {"Authorization": "x"}}], "must use https"),
        ([{"origin": "https://api.github.com", "headers": {}}], "at least 1 item"),
        ([{"origin": "https://api.github.com", "headers": {"Host": "x"}}], "routing or framing"),
        ([{"origin": "https://api.github.com", "headers": {"X-Forwarded-Host": "x"}}], "routing or framing"),
        ([{"origin": "https://api.github.com", "headers": {"Authorization:": "x"}}], "invalid header name"),
        (
            [{"origin": "https://api.github.com", "headers": {"Authorization": "x", "authorization": "y"}}],
            "header names repeat",
        ),
        (
            [
                {"origin": "https://api.github.com", "headers": {"Authorization": "x"}},
                {"origin": "HTTPS://API.github.com:443/", "headers": {"Authorization": "y"}},
            ],
            r"credentials\[0\] and credentials\[1\] repeat an origin",
        ),
    ],
)
def test_http_client_credentials_reject_ambiguous_origins(credentials: list[dict[str, object]], error: str) -> None:
    with pytest.raises(ValueError, match=error):
        Settings.from_dict({"tools": {"http_client": {"credentials": credentials}}})
