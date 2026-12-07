"""本地开发 / Docker 启动入口。

本地：  python run.py            （默认 http://0.0.0.0:5000）
容器：  gunicorn -b 0.0.0.0:5000 run:application
"""

from app.main import create_app

application = create_app()

if __name__ == "__main__":
    application.run(host="0.0.0.0", port=5000, debug=False)
