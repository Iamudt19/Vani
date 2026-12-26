"""Interactive local Gmail setup. Never run on Render or commit client credentials."""
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog


def main():
    from google_auth_oauthlib.flow import InstalledAppFlow

    root = tk.Tk()
    root.withdraw()
    path = filedialog.askopenfilename(title="Select downloaded Google Desktop OAuth client",
                                      filetypes=[("Client JSON", "*.json")])
    if not path:
        return
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if "installed" not in config:
        raise SystemExit("Choose a Desktop app OAuth client.")
    flow = InstalledAppFlow.from_client_config(config, ["https://www.googleapis.com/auth/gmail.send"])
    creds = flow.run_local_server(host="127.0.0.1", port=0, prompt="consent",
                                  access_type="offline", timeout_seconds=240,
                                  authorization_prompt_message=None)
    if not creds.refresh_token:
        raise SystemExit("Google did not grant offline access. Authorize again.")
    root.title("Vani Gmail setup")
    root.deiconify()
    tk.Label(root, text="Copy each value into Render Environment. Close this window when finished.").pack(padx=18,pady=12)
    def copy(key,value):
        root.clipboard_clear()
        root.clipboard_append(value)
        status.configure(text=key+" copied. Paste it privately in Render.")
    status = tk.Label(root)
    for key,value in (("GMAIL_CLIENT_ID",creds.client_id),("GMAIL_CLIENT_SECRET",creds.client_secret),
                      ("GMAIL_REFRESH_TOKEN",creds.refresh_token)):
        tk.Button(root,text="Copy "+key,command=lambda k=key,v=value: copy(k,v)).pack(fill="x",padx=18,pady=4)
    status.pack(pady=10)
    root.mainloop()


if __name__ == "__main__":
    main()
