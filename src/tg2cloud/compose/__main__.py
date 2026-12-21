"""Direct Compose setup, offline backup and local configuration checks."""
from tg2cloud.compose.runtime import main

if __name__ == "__main__":
    from tg2cloud import install_network_policy
    install_network_policy()
    raise SystemExit(main())
