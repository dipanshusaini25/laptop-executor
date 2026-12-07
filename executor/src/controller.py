import os
import json
import requests
from openai import OpenAI

AGENT_URL = "http://127.0.0.1:8765"
MODEL = "gpt-5.6-sol"

client = OpenAI()

INSTRUCTIONS = """
You are controlling the user's Windows laptop through local tools.

Rules:
- Execute only what the user explicitly asks.
- Do not invent extra tasks.
- Prefer dedicated tools instead of shell commands when possible.
- You may perform multiple tool calls to complete one request.
- Do not delete files, format drives, change passwords, disable security,
  or perform destructive system actions unless the user explicitly requested it.
- After completing the task, briefly say what was done.
"""


TOOLS = [
    {
        "type": "function",
        "name": "open_app",
        "description": "Open a Windows application or executable.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Executable or full application path, for example notepad.exe"
                }
            },
            "required": ["path"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "open_url",
        "description": "Open a website in the user's default browser.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string"
                }
            },
            "required": ["url"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "run_command",
        "description": "Run a Windows terminal command and return stdout, stderr and exit code.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string"
                }
            },
            "required": ["command"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "read_file",
        "description": "Read a text file from the laptop.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string"
                }
            },
            "required": ["path"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "write_file",
        "description": "Create or replace a text file on the laptop.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string"
                },
                "content": {
                    "type": "string"
                }
            },
            "required": ["path", "content"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "list_files",
        "description": "List files and folders inside a directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string"
                }
            },
            "required": ["path"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "click",
        "description": "Click a screen coordinate with the mouse.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {
                    "type": "integer"
                },
                "y": {
                    "type": "integer"
                },
                "button": {
                    "type": "string",
                    "enum": ["left", "right", "middle"]
                }
            },
            "required": ["x", "y", "button"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "mouse_move",
        "description": "Move the mouse to a screen coordinate.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {
                    "type": "integer"
                },
                "y": {
                    "type": "integer"
                },
                "duration": {
                    "type": "number"
                }
            },
            "required": ["x", "y", "duration"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "type_text",
        "description": "Type text into the currently focused application.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string"
                },
                "interval": {
                    "type": "number"
                }
            },
            "required": ["text", "interval"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "hotkey",
        "description": "Press a keyboard shortcut such as Ctrl+A, Ctrl+S or Alt+Tab.",
        "parameters": {
            "type": "object",
            "properties": {
                "keys": {
                    "type": "array",
                    "items": {
                        "type": "string"
                    }
                }
            },
            "required": ["keys"],
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "mouse_position",
        "description": "Get the current mouse cursor coordinates.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "take_screenshot",
        "description": "Take a screenshot of the laptop screen.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False
        }
    },

    {
        "type": "function",
        "name": "get_processes",
        "description": "Get currently running Windows processes.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False
        }
    }
]


def agent_get(endpoint):
    try:
        r = requests.get(
            AGENT_URL + endpoint,
            timeout=130
        )

        r.raise_for_status()
        return r.json()

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


def agent_post(endpoint, data):
    try:
        r = requests.post(
            AGENT_URL + endpoint,
            json=data,
            timeout=130
        )

        r.raise_for_status()
        return r.json()

    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }


def execute_tool(name, args):

    print(f"\n[TOOL] {name}")
    print(args)

    if name == "open_app":
        return agent_post(
            "/open-app",
            {"path": args["path"]}
        )

    if name == "open_url":
        return agent_post(
            "/open-url",
            {"url": args["url"]}
        )

    if name == "run_command":
        return agent_post(
            "/run",
            {"command": args["command"]}
        )

    if name == "read_file":
        return agent_post(
            "/read-file",
            {"path": args["path"]}
        )

    if name == "write_file":
        return agent_post(
            "/write-file",
            {
                "path": args["path"],
                "content": args["content"]
            }
        )

    if name == "list_files":
        return agent_post(
            "/list-files",
            {"path": args["path"]}
        )

    if name == "click":
        return agent_post(
            "/click",
            {
                "x": args["x"],
                "y": args["y"],
                "button": args["button"]
            }
        )

    if name == "mouse_move":
        return agent_post(
            "/mouse-move",
            {
                "x": args["x"],
                "y": args["y"],
                "duration": args["duration"]
            }
        )

    if name == "type_text":
        return agent_post(
            "/type",
            {
                "text": args["text"],
                "interval": args["interval"]
            }
        )

    if name == "hotkey":
        return agent_post(
            "/hotkey",
            {"keys": args["keys"]}
        )

    if name == "mouse_position":
        return agent_get("/mouse-position")

    if name == "take_screenshot":
        return agent_get("/screenshot")

    if name == "get_processes":
        return agent_get("/processes")

    return {
        "ok": False,
        "error": f"Unknown tool: {name}"
    }


def run_task(user_request):

    response = client.responses.create(
        model=MODEL,
        instructions=INSTRUCTIONS,
        tools=TOOLS,
        input=user_request
    )

    for _ in range(20):

        tool_calls = [
            item
            for item in response.output
            if item.type == "function_call"
        ]

        if not tool_calls:
            print("\nAI:", response.output_text)
            return

        outputs = []

        for call in tool_calls:

            try:
                args = json.loads(call.arguments)
            except Exception:
                args = {}

            result = execute_tool(
                call.name,
                args
            )

            print("[RESULT]")
            print(result)

            outputs.append({
                "type": "function_call_output",
                "call_id": call.call_id,
                "output": json.dumps(result)
            })

        response = client.responses.create(
            model=MODEL,
            instructions=INSTRUCTIONS,
            tools=TOOLS,
            previous_response_id=response.id,
            input=outputs
        )

    print("\nStopped: too many consecutive actions.")


def main():

    print("")
    print("===================================")
    print("      LOCAL AI COMPUTER AGENT")
    print("===================================")
    print("Type a task normally.")
    print("Type 'exit' to quit.")
    print("")

    while True:

        task = input("YOU > ").strip()

        if not task:
            continue

        if task.lower() in ["exit", "quit"]:
            break

        try:
            run_task(task)

        except Exception as e:
            print("\nERROR:", e)


if __name__ == "__main__":
    main()