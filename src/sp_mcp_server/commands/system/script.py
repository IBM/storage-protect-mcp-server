from typing import Any, Dict
from ..base import BaseCommand, validate_sp_identifier, sanitize_sp_description, ReadOnlyQuery

class DefineScript(BaseCommand):
    @property
    def name(self) -> str:
        return "define_script"
    
    @property
    def required_privilege(self) -> str:
        return "system"
    @property
    def description(self) -> str:
        return (
            "- Description: Defines a new **Automation Script** based on a file's content.\n\n"
            "**Input Parameters**:\n"
            "- script_name (Required): Name of the script.\n"
            "- description (Optional): Description of the script.\n"
            "- line (Optional): Initial script command line.\n\n"
            "**Output Parameters**:\n"
            "- Result: Success message indicating the script was defined."
        )
        
    @property
    def args_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "script_name": {"type": "string", "description": "Script name."},
                "description": {"type": "string", "description": "Description."},
                "line": {"type": "string", "description": "Initial script command line."}
            },
            "required": ["script_name"]
        }
        
    def execute(self, arguments: Dict[str, Any]) -> str:
        script_name = arguments.get("script_name", "")
        try:
            validate_sp_identifier(script_name, "script_name")
        except ValueError as e:
            return f"Error defining script: {str(e)}"

        cmd = f"DEFINE SCRIPT {script_name}"
        if arguments.get("description"):
            desc = sanitize_sp_description(arguments["description"])
            cmd += f' DESCRIPTION="{desc}"'
        if arguments.get("line"):
            line = arguments["line"].replace('"', '')
            cmd += f' "{line}"'
        return self._execute_simple_query(cmd)

class UpdateScript(BaseCommand):
    @property
    def name(self) -> str:
        return "update_script"
    @property
    def required_privilege(self) -> str:
        return "system"
    @property
    def description(self) -> str:
        return (
            "- Description: Updates an existing **Automation Script**.\n\n"
            "**Input Parameters**:\n"
            "- script_name (Required): Name of the script.\n"
            "- description (Optional): New description of the script.\n"
            "- line (Optional): Command line to update/append.\n\n"
            "**Output Parameters**:\n"
            "- Result: Success message indicating the script was updated."
        )
    @property
    def args_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "script_name": {"type": "string", "description": "Script name."},
                "description": {"type": "string", "description": "Description."},
                "line": {"type": "string", "description": "Command line to update/append."}
            },
            "required": ["script_name"]
        }
    def execute(self, arguments: Dict[str, Any]) -> str:
        script_name = arguments["script_name"]
        validate_sp_identifier(script_name, "script_name", kind="script")
        cmd = f"UPDATE SCRIPT {script_name}"
        if arguments.get("line"): cmd += f" \"{arguments['line']}\""
        if arguments.get("description"): cmd += f" DESCRIPTION=\"{arguments['description']}\""
        return self._execute_simple_query(cmd)

class DeleteScript(BaseCommand):
    @property
    def name(self) -> str:
        return "delete_script"
    @property
    def required_privilege(self) -> str:
        return "system"
    @property
    def description(self) -> str:
        return (
            "- Description: Deletes an **Automation Script**.\n\n"
            "**Input Parameters**:\n"
            "- script_name (Required): Name of the script.\n\n"
            "**Output Parameters**:\n"
            "- Result: Success message indicating the script was deleted."
        )
    @property
    def args_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "script_name": {"type": "string", "description": "Script name."}
            },
            "required": ["script_name"]
        }
    def execute(self, arguments: Dict[str, Any]) -> str:
        return self._execute_simple_query(f"DELETE SCRIPT {arguments['script_name']}")

class QueryAutomationScript(ReadOnlyQuery, BaseCommand):
    @property
    def name(self) -> str:
        return "query_automation_script"

    @property
    def required_privilege(self) -> str:
        return "any"
    @property
    def description(self) -> str:
        return (
            "- Description: Query defined **Automation Scripts** on the server.\n\n"
            "**Input Parameters**:\n"
            "- script_name (Optional): Script name.\n\n"
            "**Output Parameters**:\n"
            "- Script Name: Name of the script.\n"
            "- Description: What the script does.\n"
            "- Lines: Number of lines in the script."
        )

    @property
    def args_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                 "script_name": {"type": "string", "description": "Script name."}
            }
        }

    def execute(self, arguments: Dict[str, Any]) -> str:
        cmd = "QUERY SCRIPT"
        if arguments.get("script_name"):
             cmd += f" {arguments['script_name']}"
        return self._execute_simple_query(cmd)
