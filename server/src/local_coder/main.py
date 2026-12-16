import uvicorn

from local_coder.app import create_app


def main():
    app = create_app()
    print("\nLocal Coder Studio: http://127.0.0.1:8787")
    print("Paste this local session token into the client:")
    print(app.state.token)
    print("Every model request and tool action will wait for your approval.\n")
    # Keep the control port fixed; model subprocesses explicitly cannot contact it.
    uvicorn.run(app, host="127.0.0.1", port=8787, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
