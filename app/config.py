"""Application configuration powered by Pydantic Settings."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # App environment
    APP_ENV: Literal["development", "test", "production"] = "development"
    LOG_LEVEL: str = "INFO"
    JWT_SECRET: str = "insecure-dev-secret-change-in-production-stampede-jwt"
    JWT_EXPIRE_MINUTES: int = 30
    ADMISSION_TOKEN_SECRET: str = "insecure-dev-secret-change-in-production-stampede-admission"

    # Datastores
    DATABASE_URL: str = "postgresql://stampede:stampede@localhost:5432/stampede"
    REDIS_URL: str = "redis://localhost:6379/0"

    # Kafka
    KAFKA_BOOTSTRAP_SERVERS: str = "localhost:9092"
    KAFKA_CONSUMER_GROUP_PREFIX: str = "stampede"
    KAFKA_MAX_RETRIES: int = 3

    # Business Defaults
    DEFAULT_HOLD_TTL_SECONDS: int = 300
    CHECKOUT_GRACE_SECONDS: int = 60
    ORDER_TIMEOUT_SECONDS: int = 300
    ADMISSION_TTL_SECONDS: int = 600
    PAYMENT_FAILURE_RATE: float = 0.2
    PAYMENT_MIN_LATENCY_MS: int = 100
    PAYMENT_MAX_LATENCY_MS: int = 1500

    # Pricing Engine Defaults
    PRICING_ALPHA: float = 0.8
    PRICING_BETA: float = 0.6
    PRICING_TARGET_VELOCITY: int = 60
    PRICING_RECOMPUTE_SECONDS: int = 5
    PRICING_MAX_STEP_PERCENT: int = 10

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached singleton instance of application settings."""
    return Settings()
