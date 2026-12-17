"""Local entry point: python run.py
On EC2, Gunicorn runs the app instead: gunicorn -w 2 -b 0.0.0.0:8000 "app:create_app()"
"""
from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, debug=True)
