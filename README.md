# Laptop Executor: let an AI assistant work on your laptop

When you work with ChatGPT or Claude, you keep copying files and folders into the chat to give it context, and then you do the actual work yourself. Laptop Executor connects the AI directly to the laptop instead. The AI reads the files it needs by itself and then acts: opens apps, drives the browser, edits files and runs terminal commands. You can control it from another device, watch progress live, and link two or three laptops so heavy jobs such as ML training can run across them.

## The three parts

| Folder | What it does |
|---|---|
| [`executor/`](executor) | The agent that runs on the laptop. A FastAPI service (100+ endpoints) for files, terminals, apps, windows, mouse and keyboard, processes and a controlled browser. It confirms each step from screenshots and connects **out** to a bridge, so the laptop needs no open ports. Windows is the main platform, with a macOS adapter. |
| [`video-watch/`](video-watch) | An MCP server with **40 tools**: browser control with Playwright, watching videos as frames, audio capture with Whisper transcription, and Blender scene control. Any MCP client (Claude Code, Codex, ChatGPT connectors) can use it, locally or through a secure tunnel. |
| [`relay/`](relay) | Joins several laptops behind **one** MCP address. Each laptop runs a small agent that connects out to the relay with its own key; the AI picks a laptop by its `device_id`, so jobs can be started and tracked on any of them from one place. |

```
                 AI assistant (MCP client)
                           │  one MCP URL + token
                           ▼
                   ┌──── relay ────┐
                   │ per-device keys│
                   └───▲───────▲────┘
        outbound poll  │       │  outbound poll
            ┌──────────┴─┐   ┌─┴──────────┐
            │  laptop-1  │   │  laptop-2  │
            │ video-watch│   │ video-watch│
            │ + executor │   │ + executor │
            └────────────┘   └────────────┘
```

## Safety choices

- **Outbound connections only:** the executor, the device agents and the tunnel all connect out, so no port is opened on the laptop.
- **Secrets stay out of the code:** tokens and device keys are read from files in the user's home folder (`~/.video-watch/`) and, on Windows, protected with DPAPI. None are in this repository.
- **Separate key per device:** the relay checks every device with its own key (constant-time comparison), and the device agents never retry a tool call by themselves, so a command is not run twice.
- **Separate browser profile:** the AI's Edge window uses its own profile and debugging port, apart from the user's browser.

## Tech

Python, FastAPI, Playwright, MCP (Model Context Protocol), WebSockets, Whisper, PyAutoGUI, PowerShell, systemd, ngrok / Cloudflare tunnels, Chrome extension (JavaScript).

## Running it

- **Video Watch MCP server:** see [`video-watch/README.md`](video-watch/README.md). In short, create a virtual environment, install `video-watch/requirements.txt`, then register `video-watch/server/server.py` with your MCP client, for example:
  ```sh
  claude mcp add video-watch -- <venv>/Scripts/python.exe <path>/video-watch/server/server.py
  ```
- **Executor on macOS:** `cd executor && ./setup_mac.sh`. On Windows, install the same packages with `pip`, then run `src/laptop_executor_agent.py` (the API listens on `127.0.0.1:8765`) or `src/laptop_executor_launcher.py` for the control panel.
- **Relay:** run `relay/relay.py` on a small Linux server (the `.service` files are systemd units), create per-device keys with `prepare_private_config.py`, then enrol each laptop with `Enroll-Relay.ps1`. `test_relay.py` and `test_two_devices.py` check a running relay.

## Status

A personal project that I use every day on my own laptops. It is not packaged as a product yet, and some setup steps assume Windows.

## Built with

Designed by me and built with AI coding agents (Claude Code, Codex and Antigravity), with every part tested on my own machines.

Third-party tools it works with, such as the Blender MCP add-ons, ngrok and cloudflared, are not included here; install them from their own projects.
