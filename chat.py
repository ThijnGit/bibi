#!/usr/bin/env python3
"""
Simple local chat (no file access, no tools) for any OpenAI-compatible server.

Env vars:
    LLM_URL     default http://localhost:1234/v1
    LLM_MODEL   model ID from LM Studio
    LLM_SYSTEM  optional personality / instructions
    LLM_REASONING  optional: low / medium / high / none

Commands while chatting:
    /clear   start a fresh conversation
    /exit    quit
"""
import os

from openai import OpenAI

BASE_URL = os.getenv("LLM_URL", "http://localhost:1234/v1")
MODEL = os.getenv("LLM_MODEL", "local-model")
SYSTEM = os.getenv(
    "LLM_SYSTEM",
    "You are a friendly, relaxed conversation partner. "
    "Keep answers short and natural unless asked for detail.",
)

client = OpenAI(base_url=BASE_URL, api_key="local")


def fresh():
    return [{"role": "system", "content": SYSTEM}]


def main():
    messages = fresh()
    extra = {}
    if os.getenv("LLM_REASONING"):
        extra["reasoning_effort"] = os.getenv("LLM_REASONING")

    while True:
        try:
            text = input("\nYou: ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            break
        if not text:
            continue
        if text == "/exit":
            break
        if text == "/clear":
            messages = fresh()
            print("(conversation cleared)")
            continue

        messages.append({"role": "user", "content": text})
        print("\nAI: ", end="", flush=True)
        reply = ""
        try:
            stream = client.chat.completions.create(
                model=MODEL, messages=messages, stream=True, **extra)
            for chunk in stream:
                if not chunk.choices:
                    continue
                piece = chunk.choices[0].delta.content or ""
                reply += piece
                print(piece, end="", flush=True)
            print()
        except Exception as e:
            print(f"\n(error: {e})")
            messages.pop()  # drop the failed question
            continue
        messages.append({"role": "assistant", "content": reply})


if __name__ == "__main__":
    main()
