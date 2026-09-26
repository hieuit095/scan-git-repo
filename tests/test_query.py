import os
import json
import httpx
from datetime import datetime, timedelta, timezone

from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parent.parent
from dotenv import load_dotenv
load_dotenv(_REPO_ROOT / '.env')

cutoff_date = (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d")

queries = [
    # The original query
    f"language:Python stars:8971..12000 pushed:>{cutoff_date} archived:false fork:false readme:true",
    # With is:readme
    f"language:Python stars:8971..12000 pushed:>{cutoff_date} archived:false fork:false is:readme",
]

token = os.environ.get('GITHUB_TOKEN')
for q in queries:
    query = f"""
    query {{
      search(query: "{q}", type: REPOSITORY, first: 10) {{
        repositoryCount
      }}
    }}
    """
    try:
        resp = httpx.post(
            'https://api.github.com/graphql', 
            headers={'Authorization': f'Bearer {token}'}, 
            json={'query': query}
        )
        print(f"Query: {q}")
        print("Result:", json.dumps(resp.json(), indent=2))
        print("-" * 40)
    except Exception as e:
        print("Error:", e)
