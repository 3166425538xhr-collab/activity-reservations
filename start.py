"""Start the API and Streamlit UI in separate processes; Ctrl+C stops both."""
import os
import signal
import subprocess
import sys
import time


def main():
    env = os.environ.copy()
    env_file = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.isfile(env_file):
        with open(env_file, encoding="utf-8") as settings:
            for line in settings:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    env.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    processes = [
        subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"], env=env),
        subprocess.Popen([sys.executable, "-m", "streamlit", "run", "frontend/app.py"], env=env),
    ]
    if env.get("MAINTENANCE_ENABLED", "false").casefold() == "true":
        processes.append(subprocess.Popen([sys.executable, "-m", "maintenance.controller"], env=env))
    try:
        while all(p.poll() is None for p in processes):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
        for process in processes:
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
