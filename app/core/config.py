from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    # MongoDB Configuration
    mongodb_url: str = "mongodb://localhost:27017"
    mongodb_database: str = "data_warehouse"
    mongodb_username: Optional[str] = None
    mongodb_password: Optional[str] = None
    
    # MinIO Configuration
    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadmin"
    minio_secure: bool = False
    minio_bucket_name: str = "data-warehouse"
    
    # API Configuration
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    root_path: str = ""  # When behind nginx at e.g. https://alfie.iti.gr/autodw/ set ROOT_PATH=/autodw in .env
    secret_key: str = "your-secret-key-change-this-in-production"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    
    # Kafka Configuration
    # Default to localhost for local development; deployment should override via env.
    kafka_bootstrap_servers: str = "localhost:9092"
    # Used by compose for Kafka advertised listeners; accepted here so root .env can be shared
    kafka_advertised_host: Optional[str] = None
    kafka_dataset_topic: str = "dataset-events"
    kafka_client_id: str = "data-warehouse-api"
    kafka_bias_topic: str = "bias-detection-complete-events"
    kafka_automl_topic: str = "automl-complete-events"
    kafka_xai_topic: str = "xai-complete-events"
    kafka_bias_trigger_topic: str = "bias-detection-trigger-events"
    kafka_automl_trigger_topic: str = "automl-trigger-events"
    kafka_xai_trigger_topic: str = "xai-trigger-events"
    kafka_concept_drift_trigger_topic: str = "concept-drift-trigger-events"
    kafka_concept_drift_topic: str = "concept-drift-complete-events"
    kafka_etd_hub_import_topic: str = "etd-hub-import-events"

    # Bundled static project documents (PDFs in image under /app/static_docs)
    static_docs_dir: Optional[str] = None

    # Timezone used when rendering bias/transformation PDFs (IANA name, e.g. Europe/Bucharest)
    report_timezone: str = "UTC"

    class Config:
        env_file = ".env"
        case_sensitive = False


settings = Settings()
