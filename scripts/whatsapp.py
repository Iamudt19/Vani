"""Start the text-only WhatsApp demo; credentials stay in the private .env."""
import sys
from pathlib import Path
from dotenv import load_dotenv

root = Path(__file__).resolve().parents[1]
load_dotenv(root / '.env')
sys.path.insert(0, str(root / 'server/voice'))
sys.path.insert(0, str(root))
from whatsapp_bot import main

if __name__ == '__main__':
    main()
