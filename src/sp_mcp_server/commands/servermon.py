from typing import Any, Dict, List
from .base import BaseServermonCommand, SPValidationError

# C-14: servermon options accepted from clients. The full option set is unconfirmed
# [needs live-server / IBM-documentation confirmation]; extend only from the reference.
SERVERMON_ALLOWED_ARGS = frozenset({"-standard", "-dbonly"})
SERVERMON_MAX_ARGS = 8

class RunServerMon(BaseServermonCommand):
    # Diagnostic collection only; does not change Storage Protect state.
    is_read_only = True

    @property
    def name(self) -> str:
        return "run_servermon"
    
    @property
    def required_privilege(self) -> str:
        return "operator"
    @property
    def description(self) -> str:
        return (
            "Runs the **Server Diagnostic Tool** (Servermon). This utility collects comprehensive system performance metrics, configuration data, and environment details for troubleshooting.\n"
            "**Behavior**:\n"
            "- If another servermon instance is running, this tool will automatically use the most recent diagnostics from the servermon XML directory (SP_SERVERMON_XML_DIR) instead of launching a new instance.\n"
            "- If no servermon is running, it launches a new instance with the specified arguments.\n"
            "**Input Parameters**:\n"
            "- args (Optional): List of specific arguments to customize data collection (e.g., ['-standard', '-dbonly']).\n"
            "**Output Parameters**:\n"
            "- Result: The raw output stream from the servermon utility or existing diagnostics if another instance is running.\n"
            "**Requirements**:\n"
            "- SP_SERVERMON_XML_DIR must be configured to use existing diagnostics when servermon is busy."
        )
        
    @property
    def args_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "args": {
                    "type": "array",
                    "items": {"type": "string", "enum": sorted(SERVERMON_ALLOWED_ARGS)},
                    "maxItems": SERVERMON_MAX_ARGS,
                    "description": "Arguments to pass to servermon."
                }
            }
        }
        
    def validate(self, arguments: Dict[str, Any]) -> None:
        super().validate(arguments)
        args = arguments.get("args", [])
        if args in (None, ""):
            return
        if (
            not isinstance(args, list)
            or len(args) > SERVERMON_MAX_ARGS
            or any(not isinstance(a, str) or a not in SERVERMON_ALLOWED_ARGS for a in args)
        ):
            raise SPValidationError("args")

    def execute(self, arguments: Dict[str, Any]) -> str:
        args = arguments.get("args") or []
        return self._execute_servermon(args)
