"""설정 불러오기. ~/.ohbuba/config.yaml이 없으면 기본값을 쓴다."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ohbuba import config_schema
from ohbuba.errors import ConfigError
from ohbuba.pricing import PriceTable, parse_price_table

DEFAULTS: dict[str, Any] = {
    "budget": {
        "daily_usd": 50,
        "task_soft_limit_tokens": 4_000_000,
        # 공개 가격표 환산용(USD / 100만 토큰). 비어 있거나 형식이 틀리면 하루 상한을 적용하지 않는다.
        "prices_usd_per_mtok": {
            "default": {"input": 2.00, "cached_input": 0.50, "output": 6.00},
            "long_context": {
                "threshold_tokens": 200_000,
                "input": 4.00,
                "cached_input": 1.00,
                "output": 12.00,
            },
        },
        "price_note": (
            "docs.x.ai/developers/pricing, 2026-12-13 확인. "
            "구독(OAuth)이라 청구액이 아닌 환산값"
        ),
        # 공급자 내장 검색 1회당 환산액(공개 단가 1,000회 $5). 응답은 호출 횟수를 보고하므로 횟수에 곱한다.
        "search_usd_per_call": 0.005,
    },
    "model": {"provider": "xai", "name": "grok-4.7", "cache_key": "per_session"},
    "context": {
        "working_set_max_tokens": 120_000,  # 사용자 결정(작업 8이 40,000에 걸려 120,000으로 올림). 경고는 70%
        "warn_at": 0.7,
        "auto_compact_tokens": 100_000,  # 2F-14: 직전 입력이 이 값(또는 가격 구간 경계의 75%) 이상이면 자동 압축. 맥락 상한보다 낮게(사용자 결정)
        "auto_compact_stage1_min_share": 0.10,  # 2F-16: 1단계가 줄인 양이 줄이기 전 크기의 이 비율보다 작으면 요약 압축으로 넘어간다
        "tool_output_max_chars": 8000,
        "tool_output_max_lines": 200,
    },
    "run_time_limit_min": 30,
    "slow_call_sec": 60,
    "profiles": ["coder", "general"],
    "tools": {
        "edit": {"require_range": True},
        "shell": {"container": False, "warn_risky": True, "env_secrets": "strip"},
        # 공급자 내장 웹 검색. 끄면 모델 요청에 검색 도구를 싣지 않는다(web_fetch는 그대로 쓸 수 있다).
        "web": {"search_enabled": True},
    },
    "policy": {
        "workspace": ["~/code/**"],
        "trusted": [],
        "approve_outside": "each",
        "hash_lock": ["send", "delete"],
    },
    "approval_channel": "cli",
    "limits": {
        "plan_calls_per_turn": 3,
        "repeat_warn_at": 3,
        "shell_timeout_sec": 120,
        "shell_timeout_max_sec": 600,
        "search_max_results": 50,
        "tail_max_tokens": 300,
        "check_retries": 3,
        "check_retry_max_tokens": 400_000,
        "check_timeout_sec": 120,
        "plan_max_tokens": 600_000,
        "review_per_session": 1,
        "review_max_tokens": 400_000,
        "review_timeout_sec": 120,
    },
}



def ohbuba_home() -> Path:
    """상태 폴더. 시험에서는 OHBUBA_HOME으로 바꾼다."""
    override = os.environ.get("OHBUBA_HOME")
    return Path(override) if override else Path.home() / ".ohbuba"


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


# 채널·승인·큐·첨부 설정은 스키마가 기본값을 선언한다. 이미 있는 블록(limits)은 합친다
DEFAULTS.update(_merge(DEFAULTS, config_schema.defaults()))


def _positive_number(raw: dict[str, Any], key: str) -> float:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigError(
            f"설정 `{key}` 값이 올바르지 않음: {value!r}",
            "0보다 큰 숫자여야 합니다.",
            f"config.yaml의 `{key}`를 양수로 고치세요.",
        )
    return float(value)


@dataclass(frozen=True)
class Config:
    raw: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(DEFAULTS))
    warnings: tuple[str, ...] = ()  # 모르는 설정 키 같은 경고(값은 지우지 않고 유지)

    @property
    def provider(self) -> str:
        return str(self.raw["model"]["provider"])

    @property
    def model_name(self) -> str:
        name = str(self.raw["model"]["name"])
        if self.provider == "claude-cli":  # provider만 바꾼 설정 파일: 그 공급자의 첫 모델을 쓴다
            from ohbuba.models.provider import model_catalog

            names = [m.name for m in model_catalog(self.provider)]
            return name if name in names else names[0]
        return name

    @property
    def run_time_limit_min(self) -> float:
        return _positive_number(self.raw, "run_time_limit_min")

    @property
    def slow_call_sec(self) -> float:
        return _positive_number(self.raw, "slow_call_sec")

    def limit(self, key: str) -> int:
        return int(self.raw["limits"][key])

    @property
    def context_max_tokens(self) -> int:
        return int(self.raw["context"]["working_set_max_tokens"])

    @property
    def auto_compact_tokens(self) -> int:
        return int(self.raw["context"].get("auto_compact_tokens", 100_000))

    @property
    def auto_compact_stage1_min_share(self) -> float:
        return float(self.raw["context"].get("auto_compact_stage1_min_share", 0.10))

    @property
    def context_warn_at(self) -> float:
        return float(self.raw["context"]["warn_at"])

    @property
    def daily_usd(self) -> float:
        return float(self.raw["budget"]["daily_usd"])

    @property
    def task_soft_limit_tokens(self) -> int:
        return int(self.raw["budget"]["task_soft_limit_tokens"])

    @property
    def search_usd_per_call(self) -> float:
        value = self.raw.get("budget", {}).get("search_usd_per_call", 0.005)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            return 0.0
        return float(value)

    @property
    def web_search_enabled(self) -> bool:
        web = (self.raw.get("tools") or {}).get("web") or {}
        return bool(web.get("search_enabled", True))

    @property
    def reasoning_scheduled(self) -> str:
        """예약 실행의 추론 강도 시작값."""
        return str((self.raw.get("reasoning") or {}).get("scheduled") or "medium")

    def price_table(self, model: str = "") -> PriceTable | None:
        """model을 주면 그 모델 공급자의 가격표, 없으면 설정한 공급자의 것. Claude의 가격은 공급자 선언에 있다."""
        from ohbuba.models.provider import CLAUDE_PRICES, provider_of

        configured = str((self.raw.get("model") or {}).get("provider", "xai"))
        if (provider_of(model, configured) if model else configured) == "claude-cli":
            return parse_price_table(CLAUDE_PRICES.get(model or self.model_name))  # 모델별 단가. 선언 시험이 모든 Claude 모델에 단가가 있음을 지킨다
        budget = self.raw.get("budget")
        if not isinstance(budget, dict):
            return None
        return parse_price_table(budget.get("prices_usd_per_mtok"))

    def approval_policy(self):
        """채널 승인 정책(설정 approvals.*)."""
        from ohbuba.gateway.cards import ApprovalPolicy
        from ohbuba.skills.store import SkillSettings

        a = self.raw["approvals"]
        return ApprovalPolicy(
            card_ttl_min=float(a["card_ttl_min"]), confirm_hash_chars=int(a["confirm_hash_chars"]),
            confirm_timeout_sec=float(a["confirm_timeout_sec"]),
            approve_high_risk_remote=bool(a["approve_high_risk_remote"]),
            approve_high_risk_telegram=bool(self.raw["channels"]["telegram"]["approve_high_risk"]),
            approve_user_tools_remote=SkillSettings.from_raw(self.raw).tools_remote_any,
            max_total_wait_min=float(a["max_total_wait_min"]), max_approvals_per_task=int(a["max_approvals_per_task"]),
            remind_after_min=float(a["remind_after_min"]), warn_wait_min=float(a["warn_wait_min"]),
            alert_after_sec=float(a["alert_after_sec"]),
        )

    @property
    def max_concurrent_conversations(self) -> int:
        return int(self.raw["limits"]["max_concurrent_conversations"])

    @property
    def queue_max_waiting(self) -> int:
        return int(self.raw["queue"]["max_waiting"])

    @property
    def queue_midrun_apply(self) -> bool:
        return bool(self.raw["queue"]["midrun_apply"])

    @property
    def workspace_patterns(self) -> list[str]:
        return [str(p) for p in self.raw["policy"]["workspace"]]


def read_problem(exc: Exception) -> str:
    """설정 파일을 읽지 못한 이유를 쉬운 말로(내부 예외 이름 대신). 문법 오류면 줄 번호를 붙인다."""
    if isinstance(exc, yaml.YAMLError):
        mark = getattr(exc, "problem_mark", None)
        where = f"({mark.line + 1}번째 줄 근처)" if mark is not None else ""
        return f"YAML 문법 오류{where}입니다. 들여쓰기와 `키: 값`의 콜론 뒤 띄어쓰기를 확인하세요."
    if isinstance(exc, UnicodeDecodeError):
        return "UTF-8 글자가 아닌 내용이 들어 있습니다."
    return "파일을 열 수 없습니다(권한이나 경로를 확인하세요)."


def read_config_file(path: Path) -> dict[str, Any]:
    """config.yaml을 읽어 표로 돌려준다(없으면 빈 표). 시작할 때와 설정을 저장할 때가 같은 안내를 쓰도록 한 곳에 둔다
    (점검 A 낮음 7-22)."""
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(
            "설정 파일을 읽을 수 없음",
            read_problem(exc),
            "config.yaml의 문법을 확인하거나 파일을 지우고 기본값으로 시작하세요.",
        ) from exc
    if not isinstance(data, dict):
        raise ConfigError(
            "설정 파일의 최상위가 표(키: 값)가 아님",
            f"{type(data).__name__} 형식입니다.",
            "config.yaml을 `키: 값` 형식으로 고치세요.",
        )
    return data


def _check_sections(data: dict[str, Any], defaults: dict[str, Any], prefix: str, warnings: list[str]) -> None:
    """묶음이어야 할 자리에 다른 값이 있으면 이유를 말한다. 빈 묶음은 적지 않은 것과 같이 보고 알린다."""
    for key in list(data):
        base, path = defaults.get(key), f"{prefix}{key}"
        if not isinstance(base, dict) or path in config_schema.BY_PATH:
            continue
        value = data[key]
        if value is None:
            del data[key]
            warnings.append(f"설정 `{path}`이(가) 비어 있어 기본값을 씁니다.")
        elif not isinstance(value, dict):
            raise ConfigError(f"설정 `{path}` 형식이 올바르지 않음: {value!r}",
                              "아래에 항목을 `이름: 값`으로 적는 묶음이어야 합니다.",
                              f"config.yaml의 `{path}`를 고치거나 그 줄을 지우세요.")
        else:
            _check_sections(value, base, f"{path}.", warnings)


def load_config(path: Path | None = None) -> Config:
    path = path if path is not None else ohbuba_home() / "config.yaml"
    if not path.is_file():
        return Config()
    data = read_config_file(path)
    emptied: list[str] = []
    _check_sections(data, DEFAULTS, "", emptied)
    warnings = config_schema.validate(data, known_roots=frozenset(DEFAULTS),
                                      known_keys={"limits": frozenset(DEFAULTS["limits"]), "context": frozenset(DEFAULTS["context"])})
    config = Config(_merge(DEFAULTS, data), (*emptied, *warnings))
    # 값 검사를 시작할 때 한 번에 한다.
    _ = (config.run_time_limit_min, config.slow_call_sec)
    return config
