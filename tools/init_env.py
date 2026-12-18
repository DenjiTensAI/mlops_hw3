import secrets
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def main() -> None:
    if not ENV_FILE.exists():
        ENV_FILE.touch(mode=0o600)
    ENV_FILE.chmod(0o600)
    content = ENV_FILE.read_text(encoding="utf-8")
    names = [
        "POSTGRES_PASSWORD",
        "NIMBUS_TOKEN_ALICE",
        "NIMBUS_TOKEN_ANTON",
        "NIMBUS_TOKEN_OLGA",
        "NIMBUS_TOKEN_BORIS",
        "MODEL_GATEWAY_KEY",
    ]
    lines = content.splitlines()
    positions = {line.partition("=")[0].strip(): i for i, line in enumerate(lines) if "=" in line}
    added = 0
    for name in names:
        index = positions.get(name)
        if index is None:
            lines.append(f"{name}={secrets.token_urlsafe(32)}")
        elif not lines[index].partition("=")[2].strip():
            lines[index] = f"{name}={secrets.token_urlsafe(32)}"
        else:
            continue
        added += 1
    if added:
        ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Added {added} credentials to .env")


if __name__ == "__main__":
    main()
