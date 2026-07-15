import yaml
from sqlalchemy import create_engine, text

# Read settings from config.yaml (no hard-coded DB path)
with open("config.yaml") as f:
    config = yaml.safe_load(f)

db_url = config["database"]["url"]      # "sqlite:///recon.db"
engine = create_engine(db_url)          # the ONE line that changes for Postgres

with engine.connect() as conn:
    version = conn.execute(text("SELECT sqlite_version()")).scalar()
    print(f"Connected OK. SQLite version: {version}")