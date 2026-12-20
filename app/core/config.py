from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8', extra='ignore')
    app_name: str = 'Relay Workflow API'
    environment: str = 'development'
    database_url: str = 'sqlite:///./data/relay_fastapi.db'
    jwt_secret: str = 'CHANGE-ME-use-a-long-random-secret-at-least-32-bytes'
    jwt_algorithm: str = 'HS256'
    access_token_minutes: int = 30
    max_payload_bytes: int = 1_048_576
    cors_origins: str = 'http://localhost:3000,http://127.0.0.1:3000'
    bootstrap_admin_key: str = ''

settings = Settings()
