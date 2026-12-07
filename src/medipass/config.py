"""환경 설정 로더 (비밀키 SecretStr 마스킹 적용)."""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"


class Settings(BaseSettings):
    """애플리케이션 환경변수 설정."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 공공데이터포털 (건강보험심사평가원 4대 API 공통 인증키)
    data_go_kr_api_key: SecretStr = Field(default=SecretStr(""))

    # 네이버 클라우드 플랫폼 (NCP Maps: Geocoding / Reverse Geocoding / Dynamic Map)
    ncp_map_client_id: SecretStr = Field(default=SecretStr(""))
    ncp_map_client_secret: SecretStr = Field(default=SecretStr(""))

    # 선택 폴백 (브이월드 / 카카오 로컬 — 미설정 시 자동 생략)
    vworld_api_key: SecretStr = Field(default=SecretStr(""))
    kakao_rest_api_key: SecretStr = Field(default=SecretStr(""))

    # Google Gemini API (gemini-3.8-flash 멀티모달 영수증 스캐너 & 실시간 에이전트 채팅)
    # MEDIPASS_GEMINI_API_KEY를 우선 사용하여 OS 전역의 구형 GEMINI_API_KEY 충돌을 방지
    medipass_gemini_api_key: SecretStr = Field(default=SecretStr(""))
    gemini_api_key: SecretStr = Field(default=SecretStr(""))
    gemini_model: str = Field(default="gemini-3.8-flash")

    # 심평원 확정 서비스 버전 (공식 명세 기준)
    hira_madm_version: str = Field(default="2.8")
    hira_hosp_service: str = Field(default="hospInfoServicev2")
    hira_asm_service: str = Field(default="hospAsmInfoService1")

    app_env: str = Field(default="development")
    port: int = Field(default=8080)
    log_level: str = Field(default="INFO")
    http_timeout_seconds: float = Field(default=2.5, gt=0.1, le=15.0)
    cache_ttl_seconds: int = Field(default=86400, ge=60)

    def has_hira_key(self) -> bool:
        return bool(self.data_go_kr_api_key.get_secret_value().strip())

    def has_naver_map_key(self) -> bool:
        return bool(
            self.ncp_map_client_id.get_secret_value().strip()
            and self.ncp_map_client_secret.get_secret_value().strip()
        )

    def has_kakao_key(self) -> bool:
        return bool(self.kakao_rest_api_key.get_secret_value().strip())

    def has_vworld_key(self) -> bool:
        return bool(self.vworld_api_key.get_secret_value().strip())

    def get_effective_gemini_api_key(self) -> str:
        primary = self.medipass_gemini_api_key.get_secret_value().strip()
        if primary:
            return primary
        return self.gemini_api_key.get_secret_value().strip()

    def has_gemini_key(self) -> bool:
        return bool(self.get_effective_gemini_api_key())


def get_settings() -> Settings:
    return Settings()
