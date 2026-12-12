FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY configs ./configs
COPY pyproject.toml ./

# 数据目录（history.db 等状态）以挂卷持久化，勿打进镜像：
#   docker run -d --name forest-clock -p 127.0.0.1:8765:8765 \
#     -v "$PWD/data/dashboard:/app/data/dashboard" \
#     --env-file ~/.config/forest-clock/dashboard.env forest-clock
VOLUME ["/app/data/dashboard"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=4)"

CMD ["python3", "src/ui/dashboard_server.py", "--port", "8765"]
