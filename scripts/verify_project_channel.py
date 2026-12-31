"""Default is a local configuration check. Sending requires an exact approved job ID."""

import argparse
import asyncio
import json

import httpx

from super_agent.delegations.bridge import Gateway, dispatch


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True)
    parser.add_argument("--dispatch-approved", metavar="OUTBOUND_ID")
    parser.add_argument("--version", type=int, default=1)
    args = parser.parse_args()
    cfg = Gateway()
    if args.provider != cfg.provider:
        parser.error("Select the configured provider")
    if not args.dispatch_approved:
        print(
            json.dumps(
                {
                    "provider": cfg.provider,
                    "signing_configured": bool(cfg.signing_key),
                    "external_io": False,
                }
            )
        )
        return
    if not cfg.send or cfg.provider in {"meeting", "google"}:
        parser.error("This gateway cannot send")
    async with cfg.service() as api, httpx.AsyncClient(trust_env=False, timeout=10) as client:
        result = await dispatch(cfg, api, client, args.dispatch_approved, args.version)
        print(
            json.dumps(
                {"provider": cfg.provider, "state": result["state"], "version": result["version"]}
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
