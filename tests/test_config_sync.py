import sys, tempfile
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import logging
logging.disable(logging.WARNING)

from models import ScanConfig
from scanner import SearchSpaceSharder

config = ScanConfig(
    github_tokens=['test'], minimax_api_key='test',
    star_range_min=5000, star_range_max=10000,
    target_languages=['python', 'javascript']
)

with tempfile.TemporaryDirectory() as tmpdir:
    sp = Path(tmpdir) / '.scan_state.json'
    
    print("=" * 60)
    print("TEST 1: Saved range 500..550 (completely below new config 5000..10000)")
    sp.write_text('{"current_lang_index":0,"current_star_max":550,"current_star_min":500}')
    sharder = SearchSpaceSharder(config, sp)
    print(f"  Result: star_min={sharder.state['current_star_min']}, star_max={sharder.state['current_star_max']}")
    print(f"  Expected: 9951..10000 (reinitialize to top of new config)")
    print(f"  PASS" if sharder.state['current_star_max'] == 10000 else f"  FAIL")
    
    print("=" * 60)
    print("TEST 2: Saved range 14950..15000 (completely above new config 5000..10000)")
    sp.write_text('{"current_lang_index":0,"current_star_max":15000,"current_star_min":14950}')
    sharder = SearchSpaceSharder(config, sp)
    print(f"  Result: star_min={sharder.state['current_star_min']}, star_max={sharder.state['current_star_max']}")
    print(f"  Expected: 9951..10000 (reinitialize to top of new config)")
    print(f"  PASS" if sharder.state['current_star_max'] == 10000 else f"  FAIL")
    
    print("=" * 60)
    print("TEST 3: Saved range 9451..9500 (within new config 5000..10000)")
    sp.write_text('{"current_lang_index":0,"current_star_max":9500,"current_star_min":9451}')
    sharder = SearchSpaceSharder(config, sp)
    print(f"  Result: star_min={sharder.state['current_star_min']}, star_max={sharder.state['current_star_max']}")
    print(f"  Expected: 9451..9500 (preserve existing position)")
    print(f"  PASS" if sharder.state['current_star_min'] == 9451 and sharder.state['current_star_max'] == 9500 else f"  FAIL")
    
    print("=" * 60)
