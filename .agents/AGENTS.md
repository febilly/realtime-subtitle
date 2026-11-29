# Realtime Subtitle Project Rules

## Running Tests
- Always run the test suite using `python -m pytest` from the workspace root.
- Do NOT use virtualenv-specific binary paths like `.venv\Scripts\pytest` or `.\.venv\Scripts\pytest.exe`, as these can cause CommandNotFoundException or execution policy errors in Windows PowerShell.
- The standard system `python` command is pre-configured with the required environment packages and is the correct interpreter to use.

## Screenshot Verification
- When taking screenshots to verify UI layout or visual changes, default to the application's default launch window size (`350×600` logical DIPs, see `server.py`), unless a different size is explicitly specified.
- Account for DPI scaling (e.g., Windows display scaling / `devicePixelRatio`) when configuring the viewport or window size so the rendered layout matches how the app actually appears on screen.
