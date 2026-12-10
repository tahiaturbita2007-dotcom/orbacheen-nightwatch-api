import asyncio
import os
import subprocess
import sys
from dotenv import load_dotenv

ENV_FILE = ".env"


def has_api_key() -> bool:
    load_dotenv(override=True)
    return bool(
        os.getenv("GEMINI_API_KEY", "").strip()
        or os.getenv("GROQ_API_KEY", "").strip()
        or os.getenv("OPENAI_API_KEY", "").strip()
    )


def configure_api_key_interactive() -> None:
    print("\n--- AI API Key Setup ---")
    print("To compile the English rules, you need one of the following API keys:")
    print("  [1] Google Gemini API Key (Recommended - Free from aistudio.google.com)")
    print("  [2] Groq API Key (Free & Fast from console.groq.com)")
    print("  [3] OpenAI API Key")
    choice = input("\nEnter your choice (1/2/3): ").strip()

    key_name = "GEMINI_API_KEY"
    if choice == "2":
        key_name = "GROQ_API_KEY"
    elif choice == "3":
        key_name = "OPENAI_API_KEY"

    api_key = input(f"Paste your {key_name}: ").strip()
    if not api_key:
        print("No key provided! Please try again.")
        return

    with open(ENV_FILE, "w", encoding="utf-8") as f:
        f.write(f"{key_name}={api_key}\n")

    os.environ[key_name] = api_key
    print(f"[OK] {key_name} has been saved to '{ENV_FILE}'!\n")


def main():
    print("=" * 55)
    print("   NIGHT WATCH — BYTE CITY AI HACKATHON BACKEND")
    print("=" * 55)

    if not has_api_key():
        print("\n[!] No AI API key found. Let's set it up first.")
        configure_api_key_interactive()

    while True:
        print("\nWhat would you like to do?")
        print("  [1] Start local server (Port 8000)")
        print("  [2] Test local server (Run Night 0 & All Edge-Case Tests)")
        print("  [3] Test live deployed HTTPS URL")
        print("  [4] Change API Key")
        print("  [5] Exit")

        opt = input("\nSelect an option (1-5): ").strip()

        if opt == "1":
            if not has_api_key():
                configure_api_key_interactive()
            port = input("Which port should the server run on? (Press Enter for default 8000): ").strip() or "8000"
            print(f"\n[STARTING] Server starting at: http://127.0.0.1:{port}")
            print("Press Ctrl+C to stop.\n")
            subprocess.run([sys.executable, "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", port])

        elif opt == "2":
            from test_suite import run_all_tests
            port = input("Which port is the local server running on? (Press Enter for default 8000): ").strip() or "8000"
            try:
                asyncio.run(run_all_tests(f"http://127.0.0.1:{port}"))
            except Exception as e:
                print(f"\n[ERROR] Test failed: {e}")
                print("Make sure the server (Option 1) is running in another terminal!")

        elif opt == "3":
            from test_suite import run_all_tests
            url = input("Enter your deployed HTTPS Base URL (e.g., https://my-app.onrender.com): ").strip()
            if url:
                try:
                    asyncio.run(run_all_tests(url))
                except Exception as e:
                    print(f"\n[ERROR] Live test failed: {e}")

        elif opt == "4":
            configure_api_key_interactive()

        elif opt == "5":
            print("Good luck!")
            break
        else:
            print("Please enter a valid number (1 to 5).")


if __name__ == "__main__":
    main()