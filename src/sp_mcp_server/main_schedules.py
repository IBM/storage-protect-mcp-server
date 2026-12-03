import asyncio
import logging
import sys
from .config import secure_startup
from .mcp_factory import create_mcp_server, run_server, setup_logging
from .server_groups import ISP_POLICIES_MANAGEMENT

logger = logging.getLogger("ibm-sp-mcp-server")


async def main():
    server = create_mcp_server("isp-schedules", ISP_POLICIES_MANAGEMENT)
    await run_server(server)


def main_sync():
    """Synchronous entry point for console scripts."""
    secure_startup()   # CRED-3 / RG-2 -- must run before anything reads credentials
    setup_logging()    # C-8 -- handlers are created only after the startup gate
    try:
        sys.exit(asyncio.run(main()) or 0)
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception:
        logger.exception("Server failed")
        sys.exit(1)


if __name__ == "__main__":
    main_sync()
