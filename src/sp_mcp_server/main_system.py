import asyncio
import sys
import logging
from .config import secure_startup
from .mcp_factory import create_mcp_server, run_server, setup_logging
from .server_groups import (
    ISP_SYSTEM_ADMIN, ISP_SYSTEM_CONFIG,
)

# ── CRED-3 / RG-2: permission check and dotenv loading ───────────────────────
# Configure logging
logger = logging.getLogger("ibm-sp-system")

async def main():
    logger.info("Starting ISP System Server...")
    
    # Combine all system-related commands
    all_system_commands = ISP_SYSTEM_ADMIN + ISP_SYSTEM_CONFIG
    
    server = create_mcp_server("ibm-sp-system", all_system_commands)
    await run_server(server)

def main_sync():
    """Synchronous entry point for console scripts."""
    secure_startup()
    setup_logging()
    try:
        sys.exit(asyncio.run(main()) or 0)
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as e:
        logger.exception("Server failed: %s", e)
        sys.exit(1)

if __name__ == "__main__":
    main_sync()
