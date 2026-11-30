"""Invoke calendar REST methods without exposing webhook credentials."""
import argparse
import json
import re
from pathlib import Path
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument('method', choices=['calendar.section.get', 'calendar.event.get',
                    'calendar.event.getbyid', 'calendar.event.add', 'calendar.event.update'])
    p.add_argument('--webhook-file', required=True)
    p.add_argument('--params', required=True, help='JSON parameter file')
    p.add_argument('--ca-file', help='Trusted PEM certificates; verification stays enabled')
    p.add_argument('--output', required=True)
    a = p.parse_args()
    base = Path(a.webhook_file).read_text(encoding='utf-8-sig').strip().rstrip('/')
    url = urllib.parse.urlsplit(base)
    path = re.fullmatch(r'/rest/([1-9][0-9]*)/[a-zA-Z0-9]+', url.path)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or not path or url.query or url.fragment):
        raise ValueError('Expected an HTTPS Bitrix24 webhook URL')
    owner = int(path.group(1))
    params = json.loads(Path(a.params).read_text(encoding='utf-8-sig'))
    if a.method in {'calendar.event.add', 'calendar.event.update'}:
        if not (params.get('ownerId') == owner and params.get('type') == 'user'
                and params.get('skip_time') == 'Y'
                and params.get('accessibility') == 'absent'
                and params.get('is_meeting') == 'N'):
            raise ValueError('Write personal all-day absences for the webhook owner only')
    req = urllib.request.Request(base + '/' + a.method + '.json',
        data=json.dumps(params, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST')
    context = ssl.create_default_context(cafile=a.ca_file)
    opener = urllib.request.build_opener(
        NoRedirect(), urllib.request.HTTPSHandler(context=context)
    )
    try:
        with opener.open(req, timeout=30) as r:
            result = json.load(r)
    except urllib.error.HTTPError as e:
        print(json.dumps({'http_status': e.code}))
        return 1
    except (urllib.error.URLError, TimeoutError):
        print('Connection failed; check the period before retrying any mutation.')
        return 1
    Path(a.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    if result.get('error'):
        print(json.dumps({'error': result['error']}, ensure_ascii=False))
        return 1
    data = result.get('result')
    fields = ('ID', 'NAME', 'OWNER_ID', 'SECTION_ID', 'DATE_FROM', 'DATE_TO',
              'DT_SKIP_TIME', 'ACCESSIBILITY', 'IS_MEETING', 'PERM')
    if isinstance(data, list):
        summary = [{k: item[k] for k in fields if k in item} for item in data]
    elif isinstance(data, dict):
        summary = {k: data[k] for k in fields if k in data}
    else:
        summary = data
    print(json.dumps({'result': summary}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
