FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    QUALITY_DB=/app/data/quality.db

WORKDIR /app

# 先装依赖，利用 Docker 层缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 复制应用与样例数据
COPY . .

RUN mkdir -p /app/data

EXPOSE 5000

# 单 worker + 多线程：SQLite 单文件库 + 本工具的低并发试跑场景足够，
# 且避免多进程下的写锁竞争。run:application 即 run.py 中创建的 Flask app。
CMD ["gunicorn", "-w", "1", "--threads", "4", "--timeout", "60", "-b", "0.0.0.0:5000", "run:application"]
