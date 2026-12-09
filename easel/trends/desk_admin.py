"""Issue the first administrator invitation or provision agent accounts from the deployment host."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from pydantic import Field, TypeAdapter, ValidationError

from .archive import HotspotArchive
from .desk import DeskError, EditorialDesk
from .desk_api import Input, Invitation, Username


class ProvisionedAgent(Input):
    username: Username
    display_name: str = Field(min_length=1, max_length=48)
    password_hash: str = Field(pattern=r"^[0-9a-f]{32}:[0-9a-f]{128}$")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username", nargs="?")
    parser.add_argument("display_name", nargs="?")
    parser.add_argument("--import-agents", action="store_true", help="read agent usernames and password hashes from stdin")
    args = parser.parse_args()
    try:
        desk = EditorialDesk(HotspotArchive(Path(os.environ["HOTSPOT_DB"])))
        if args.import_agents:
            if args.username or args.display_name:
                parser.error("--import-agents accepts data from stdin")
            agents = TypeAdapter(list[ProvisionedAgent]).validate_json(sys.stdin.buffer.read(65536))
            if not agents or len({agent.username for agent in agents}) != len(agents):
                parser.error("agent usernames must be unique")
            verified = desk.create_agents([agent.model_dump() for agent in agents])
            print(f"Agent accounts verified: {verified}")
        else:
            invite = Invitation(username=args.username, display_name=args.display_name, role="admin")
            print(json.dumps(desk.invite(invite.username, invite.display_name, invite.role), ensure_ascii=False))
    except DeskError as error:
        parser.exit(1, f"{error}\n")
    except ValidationError:
        parser.exit(1, "Invalid account input\n")


if __name__ == "__main__":
    main()
