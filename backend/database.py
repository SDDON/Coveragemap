import os
from neo4j import GraphDatabase
from dotenv import load_dotenv

load_dotenv()

# Use environment variables with fallbacks to support both Docker and native binary installs
URI = os.getenv("NEO4J_URI", "bolt://localhost:7687")
AUTH = (
    os.getenv("NEO4J_USER", "neo4j"),
    os.getenv("NEO4J_PASSWORD", "password")
)

try:
    # 스키마리스 선택 속성(is_global, is_modified, is_badge_attachment 등) 조회 시 발생하는
    # Neo4j GQL 01N51/01N52 알림 직렬화 오버헤드 및 드라이버(v6+) stderr 경고 폭주를 비활성화합니다.
    driver = GraphDatabase.driver(URI, auth=AUTH, notifications_min_severity="OFF")
except TypeError:
    driver = GraphDatabase.driver(URI, auth=AUTH)

def get_db():
    session = driver.session()
    try:
        yield session
    finally:
        session.close()

def close_driver():
    driver.close()
