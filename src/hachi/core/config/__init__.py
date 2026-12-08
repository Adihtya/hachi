"""Settings, paths, and first-run setup.

Code outside this package imports only the names below. The modules inside are
private: ``_settings`` defines the settings models, ``_loader`` reads them from the
settings files and the environment (the one place that reads environment
variables), ``_validate`` checks a settings file, ``_paths`` resolves Hachi's
folders, ``_timezones`` resolves the user's timezone, ``_onboarding`` runs
first-run setup, and ``_suggestion_chips`` picks the starter prompts.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.config._loader import (
        load_effective_config,
        read_env,
        set_env,
        set_env_default,
        unset_env,
        write_global_config,
    )
    from hachi.core.config._onboarding import (
        PROVIDER_KEY_URLS,
        OnboardingService,
        ProviderProbeResult,
        default_api_key_env_for,
        default_model_for,
        forget_provider_api_key,
        looks_like_env_var_name,
        persist_provider_api_key,
        persist_provider_api_key_with_fallback,
        probe_provider_connection,
        provider_requires_api_key,
        resolve_provider_model,
    )
    from hachi.core.config._paths import HachiPaths, ensure_directories, get_hachi_paths
    from hachi.core.config._settings import (
        EvalReportSettings,
        EventsSettings,
        JobsSettings,
        MemorySettings,
        ObservabilitySettings,
        PermissionTier,
        ProviderKind,
        ProviderSettings,
        ResolvedConfig,
        RetentionSettings,
        RoutingSettings,
        SearchSettings,
        VoiceSettings,
    )
    from hachi.core.config._suggestion_chips import chips_for_context, render_chips_text
    from hachi.core.config._timezones import DEFAULT_TIMEZONE, resolve_timezone_name, resolve_tzinfo
    from hachi.core.config._validate import validate_config

_EXPORTS = {
    "load_effective_config": "_loader",
    "read_env": "_loader",
    "set_env": "_loader",
    "set_env_default": "_loader",
    "unset_env": "_loader",
    "write_global_config": "_loader",
    "OnboardingService": "_onboarding",
    "PROVIDER_KEY_URLS": "_onboarding",
    "ProviderProbeResult": "_onboarding",
    "default_api_key_env_for": "_onboarding",
    "default_model_for": "_onboarding",
    "forget_provider_api_key": "_onboarding",
    "looks_like_env_var_name": "_onboarding",
    "persist_provider_api_key": "_onboarding",
    "persist_provider_api_key_with_fallback": "_onboarding",
    "probe_provider_connection": "_onboarding",
    "provider_requires_api_key": "_onboarding",
    "resolve_provider_model": "_onboarding",
    "HachiPaths": "_paths",
    "ensure_directories": "_paths",
    "get_hachi_paths": "_paths",
    "EvalReportSettings": "_settings",
    "EventsSettings": "_settings",
    "JobsSettings": "_settings",
    "MemorySettings": "_settings",
    "ObservabilitySettings": "_settings",
    "PermissionTier": "_settings",
    "ProviderKind": "_settings",
    "ProviderSettings": "_settings",
    "ResolvedConfig": "_settings",
    "RetentionSettings": "_settings",
    "RoutingSettings": "_settings",
    "SearchSettings": "_settings",
    "VoiceSettings": "_settings",
    "chips_for_context": "_suggestion_chips",
    "render_chips_text": "_suggestion_chips",
    "DEFAULT_TIMEZONE": "_timezones",
    "resolve_timezone_name": "_timezones",
    "resolve_tzinfo": "_timezones",
    "validate_config": "_validate",
}

__all__ = [
    "DEFAULT_TIMEZONE",
    "PROVIDER_KEY_URLS",
    "EvalReportSettings",
    "EventsSettings",
    "HachiPaths",
    "JobsSettings",
    "MemorySettings",
    "ObservabilitySettings",
    "OnboardingService",
    "PermissionTier",
    "ProviderKind",
    "ProviderProbeResult",
    "ProviderSettings",
    "ResolvedConfig",
    "RetentionSettings",
    "RoutingSettings",
    "SearchSettings",
    "VoiceSettings",
    "chips_for_context",
    "default_api_key_env_for",
    "default_model_for",
    "ensure_directories",
    "forget_provider_api_key",
    "get_hachi_paths",
    "load_effective_config",
    "looks_like_env_var_name",
    "persist_provider_api_key",
    "persist_provider_api_key_with_fallback",
    "probe_provider_connection",
    "provider_requires_api_key",
    "read_env",
    "render_chips_text",
    "resolve_provider_model",
    "resolve_timezone_name",
    "resolve_tzinfo",
    "set_env",
    "set_env_default",
    "unset_env",
    "validate_config",
    "write_global_config",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
