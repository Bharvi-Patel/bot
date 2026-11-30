"""Create the rag_chunks table from schema.sql.  Usage (from anywhere):  python rag/apply_schema.py
Needs RAG_DB_URL set (in the repo's .env, or in the environment)."""
import os, sys, pathlib, psycopg
from dotenv import load_dotenv

HERE = pathlib.Path(__file__).resolve().parent          # paths are relative to this file, not the working folder
load_dotenv(HERE.parent / ".env")

url = os.environ.get("RAG_DB_URL")
if not url:
    sys.exit("RAG_DB_URL is not set. Put it in .env or the environment: RAG_DB_URL=postgresql://user:pass@host/dbname?sslmode=require")
with psycopg.connect(url, autocommit=True) as con:
    con.execute((HERE / "schema.sql").read_text(encoding="utf8"))
print("rag_chunks table created")
