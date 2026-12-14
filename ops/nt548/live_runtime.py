"""Read the lab's SecureString and write the harness-only Compose environment."""

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit


AGENT_KEYS = ("AGENT_BASE_URL", "AGENT_MODEL", "AGENT_API_KEY")


def prepare(raw: str, env_file: Path) -> str:
    config = json.loads(raw)
    if not isinstance(config, dict):
        raise ValueError("expected a JSON object")
    for name in (*AGENT_KEYS, "data_s3_uri"):
        value = config.get(name)
        if not isinstance(value, str) or not value.strip() or any(ord(char) < 32 for char in value):
            raise ValueError(f"{name} must be a nonempty single-line string")

    endpoint = urlsplit(config["AGENT_BASE_URL"])
    if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username or endpoint.password:
        raise ValueError("AGENT_BASE_URL must be an HTTPS endpoint without credentials")

    source = urlsplit(config["data_s3_uri"])
    if (source.scheme != "s3" or not source.netloc or not source.path.strip("/")
            or source.username or source.password or source.query or source.fragment):
        raise ValueError("data_s3_uri must name a private S3 release prefix")

    fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as writer:
        for name in AGENT_KEYS:
            writer.write(f"{name}={config[name]}\n")
    return config["data_s3_uri"].rstrip("/") + "/"


if __name__ == "__main__":
    try:
        print(prepare(sys.stdin.read(), Path(sys.argv[1])))
    except (OSError, ValueError):
        sys.exit("nt548: invalid live runtime configuration or unable to create the harness environment")
