"""Start the admin page and API:  python -m unidb.serve   →  http://127.0.0.1:8000/admin"""
import uvicorn

from . import config

if __name__ == "__main__":
    if not config.ADMIN_PASSWORD:
        print("Note: ADMIN_PASSWORD is not set in .env, so nobody can log in to the admin page.")
    print("Admin page: http://127.0.0.1:8000/admin   ·   API docs: http://127.0.0.1:8000/api/docs")
    uvicorn.run("unidb.web.app:app", host="127.0.0.1", port=8000)
