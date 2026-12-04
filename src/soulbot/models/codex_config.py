"""Apply explicit Codex controls through advertised ACP session options."""

from __future__ import annotations

import logging
import tomllib
from copy import deepcopy

from soulacp import ACPProtocolError
from soulacp.adapters.base_client import ACPClientBase

logger = logging.getLogger(__name__)


class CodexPermissionConfigError(ACPProtocolError):
    """A rejected Host configuration, before any model prompt is submitted."""

    def __init__(self, state: str):
        if state not in {"unsupported", "unconfirmed"}:
            raise ValueError("Invalid permission configuration state")
        self.permission_state = state
        self.public_code = ("CODEX_PERMISSION_SETTINGS_UNSUPPORTED" if state == "unsupported"
                            else "CODEX_PERMISSION_UNCONFIRMED")
        super().__init__(
            f"{self.public_code}: connector did not confirm permission mode; model prompt was not sent"
        )


class CodexSessionConfigMixin:
    @property
    def codex_permission_status(self) -> dict:
        """Return configuration facts; a preset confirmation is not OS proof."""
        return deepcopy(getattr(self, "_codex_permission_status", {
            "state": "provider_default", "requested": {}, "confirmed_preset": None,
            "os_enforcement_verified": False,
        }))

    async def _initialize(self) -> None:
        await super()._initialize()
        await self._apply_codex_session_config()

    async def resume(self, session_id: str) -> bool:
        restored = await super().resume(session_id)
        if restored:
            await self._apply_codex_session_config()
        return restored

    def _requested_reasoning_effort(self) -> str | None:
        effort = self._requested_config_value("model_reasoning_effort", "CODEX_REASONING_EFFORT")
        if effort is None:
            return None
        if not isinstance(effort, str) or not effort.strip():
            raise ACPProtocolError("Explicit Codex reasoning effort must be a non-empty string")
        return effort.strip()

    def _requested_config_value(self, config_key: str, env_key: str):
        value = self._child_env_value(env_key, "") or None
        args = iter(self.config.extra_args)
        for arg in args:
            if arg in ("-c", "--config"):
                override = next(args, "")
            elif arg.startswith("--config="):
                override = arg.removeprefix("--config=")
            else:
                continue
            key, separator, raw_value = override.partition("=")
            if not separator or key.strip() != config_key:
                continue
            try:
                value = tomllib.loads(override)
                for segment in config_key.split("."):
                    value = value[segment]
            except tomllib.TOMLDecodeError:
                # Codex also accepts bare string values in CLI config overrides.
                value = raw_value.strip()
        return value

    def _requested_permission_value(self, config_key: str, env_key: str) -> str:
        value = self._requested_config_value(config_key, env_key)
        if value is None:
            return ""
        if config_key == "sandbox_workspace_write.network_access" and isinstance(value, bool):
            return "true" if value else "false"
        if not isinstance(value, str):
            raise ACPProtocolError("Codex permission configuration has an invalid value")
        return value.strip().lower()

    async def _apply_codex_session_config(self) -> None:
        self._codex_permission_status = {
            "state": "provider_default", "requested": {}, "confirmed_preset": None,
            "os_enforcement_verified": False,
        }
        try:
            sandbox = self._requested_permission_value("sandbox_mode", "CODEX_SANDBOX_MODE")
            approval = self._requested_permission_value("approval_policy", "CODEX_APPROVAL_POLICY")
            network = self._requested_permission_value(
                "sandbox_workspace_write.network_access", "CODEX_NETWORK_ACCESS"
            )
        except (ACPProtocolError, KeyError, TypeError, ValueError) as exc:
            self._codex_permission_status["state"] = "unsupported"
            raise CodexPermissionConfigError("unsupported") from exc
        requested = {name: value for name, value in (
            ("CODEX_SANDBOX_MODE", sandbox), ("CODEX_APPROVAL_POLICY", approval),
            ("CODEX_NETWORK_ACCESS", network),
        ) if value}
        self._codex_permission_status["requested"] = requested
        full_access = (
            sandbox == "danger-full-access"
            and approval == "never"
            and network in ("", "true", "1", "yes")
        )
        if requested and not full_access:
            self._codex_permission_status["state"] = "unsupported"
            logger.warning(
                "CODEX_ACP_PERMISSION_SETTINGS_NOT_APPLIED: legacy permission environment "
                "settings are not mapped to ACP permission presets; request refused before prompting"
            )
            raise CodexPermissionConfigError("unsupported")

        if full_access:
            self._codex_permission_status["state"] = "requested"
        model = self._configured_model_id()
        if model:
            await self._confirm_select_option("model", model, "model")
        effort = self._requested_reasoning_effort()
        if effort is not None:
            await self._confirm_select_option("reasoning_effort", effort, "reasoning effort")
        if full_access:
            try:
                await self._confirm_select_option("mode", "agent-full-access", "permission mode")
            except ACPProtocolError as exc:
                self._codex_permission_status["state"] = "unconfirmed"
                raise CodexPermissionConfigError("unconfirmed") from exc
            self._codex_permission_status.update(state="confirmed", confirmed_preset="agent-full-access")

    async def _confirm_select_option(self, config_id: str, value: str, label: str) -> None:
        option = next(
            (item for item in self.session_config_options if item["id"] == config_id), None
        )
        if option is None or option.get("type") != "select":
            raise ACPProtocolError(f"Codex did not advertise a {label} config option")
        allowed = ACPClientBase._select_option_values(option.get("options"), config_id=config_id)
        if value not in allowed:
            raise ACPProtocolError(f"Requested Codex {label} is not supported by this session")
        if option["currentValue"] != value:
            result = await self.set_config_option(config_id, value)
            confirmed = next((item for item in result if item["id"] == config_id), None)
            if confirmed is None or confirmed["currentValue"] != value:
                raise ACPProtocolError(f"Codex did not confirm the requested {label}")
