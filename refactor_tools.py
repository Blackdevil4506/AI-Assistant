import re
from pathlib import Path

def wrap_returns(file_path):
    content = Path(file_path).read_text(encoding='utf-8')
    
    # Add ToolResult import if not present
    if 'ToolResult' not in content:
        content = re.sub(r'from jarvis\.agent\.tools\.registry import tool\b', 'from jarvis.agent.tools.registry import tool, ToolResult', content)
    
    # Update return types in tool definitions
    content = re.sub(r'-> str:', '-> ToolResult:', content)
    content = re.sub(r'-> ToolResult \| str:', '-> ToolResult:', content)

    # Very basic regex: return f'...' or return '...'
    def replacer(match):
        prefix = match.group(1) # 'return '
        string = match.group(2) # 'f\"...\"' or '\"...\"'
        lower = string.lower()
        if any(bad in lower for bad in ['not found', 'invalid', 'could not', 'error', 'blocked', 'failed', 'security block', 'denied', 'too large']):
            return f'{prefix}ToolResult(success=False, data={string})'
        else:
            return f'{prefix}ToolResult(success=True, data={string})'

    new_content = re.sub(r'(\breturn\s+)((?:f?\"[^\"]*\")|(?:f?\'[^\']*\'))', replacer, content)
    
    # Also fix 'return err' where err is string.
    new_content = re.sub(r'(\breturn\s+)err\b', r'\1ToolResult(success=False, data=err)', new_content)
    
    Path(file_path).write_text(new_content, encoding='utf-8')

for f in ['agent/tools/web.py', 'agent/tools/files.py', 'agent/tools/system.py', 'agent/tools/memory.py']:
    try:
        wrap_returns(f)
    except Exception as e:
        print(f"Error in {f}: {e}")
