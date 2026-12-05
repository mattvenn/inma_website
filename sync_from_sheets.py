#!/usr/bin/env python3
"""
sync_from_sheets.py — fetch content from Google Sheets, write JSON files,
                       and render the site from index.template.html:
                         index.html     English page  (/)
                         es/index.html  Spanish page  (/es/)
                         sitemap.xml    both URLs with hreflang alternates
                         llms.txt       plain-text summary for AI assistants
                       Files are only rewritten when their content changes.

Optional Content-tab keys: seo_title, seo_description (per language) override
the default <title> and meta description. SITE_URL env var overrides the
canonical domain (default https://inmapiquerasramos.com).

Google Sheet must have four tabs named exactly:
  Content      — columns: key | en | es
  Services     — columns: key | label_en | label_es | title_en | title_es |
                           short_en | short_es | detail_en | detail_es
  Testimonials — columns: name | quote_en | quote_es
  Events       — columns: date | title_en | title_es | description_en |
                           description_es | location | link | link_text_en | link_text_es

Configuration: create sheets_config.json (see sheets_config.json.example).

Usage:
  python3 sync_from_sheets.py              # fetch from Sheets, write JSON + HTML
  python3 sync_from_sheets.py --render-only  # re-render HTML from existing JSON files

Cron (hourly):
  0 * * * * cd /path/to/site && python3 sync_from_sheets.py >> /var/log/sheets_sync.log 2>&1
"""

import html as _html
import json
import os
import re
import sys
import urllib.request
import urllib.error
from datetime import datetime, date as _date

SCRIPT_DIR     = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE    = os.environ.get('SHEETS_CONFIG', os.path.join(SCRIPT_DIR, 'sheets_config.json'))
DATA_DIR       = os.path.join(SCRIPT_DIR, 'data')
EVENTS_FILE    = os.path.join(SCRIPT_DIR, 'events', 'events.json')
TEMPLATE_FILE  = os.path.join(SCRIPT_DIR, 'index.template.html')
INDEX_FILE     = os.path.join(SCRIPT_DIR, 'index.html')


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def load_config():
    if not os.path.exists(CONFIG_FILE):
        print(f'ERROR: {CONFIG_FILE} not found. Copy sheets_config.json.example and fill it in.')
        sys.exit(1)
    with open(CONFIG_FILE) as f:
        cfg = json.load(f)
    sheet_id = cfg.get('sheet_id') or os.environ.get('SHEETS_ID')
    api_key  = cfg.get('api_key')  or os.environ.get('SHEETS_API_KEY')
    if not sheet_id or not api_key:
        print('ERROR: sheet_id and api_key must be set in sheets_config.json or environment.')
        sys.exit(1)
    return sheet_id, api_key


# ---------------------------------------------------------------------------
# Google Sheets API
# ---------------------------------------------------------------------------

def fetch_tab(sheet_id, api_key, tab_name):
    """Return list-of-rows for one sheet tab (first row = headers)."""
    range_enc = urllib.parse.quote(f'{tab_name}!A:Z') if hasattr(urllib, 'parse') else tab_name + '!A:Z'
    url = (
        f'https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}'
        f'/values/{urllib.request.quote(tab_name + "!A:Z")}'
        f'?key={api_key}'
    )
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        print(f'ERROR fetching tab "{tab_name}": HTTP {e.code} — {e.read().decode()}')
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f'ERROR fetching tab "{tab_name}": {e.reason}')
        sys.exit(1)
    return data.get('values', [])


def rows_to_dicts(rows):
    """Convert [[header...], [row...], ...] to [{'header': value, ...}, ...]."""
    if not rows:
        return []
    headers = [h.strip() for h in rows[0]]
    result = []
    for row in rows[1:]:
        if not any(cell.strip() for cell in row):
            continue  # skip blank rows
        d = {}
        for i, header in enumerate(headers):
            d[header] = row[i].strip() if i < len(row) else ''
        result.append(d)
    return result


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

YOUTUBE_RE = re.compile(
    r'^(?:https?://)?(?:www\.)?'
    r'(?:youtube(?:-nocookie)?\.com/(?:watch\?v=|embed/|shorts/)|youtu\.be/)'
    r'([A-Za-z0-9_-]{11})(?:[?&]\S*)?$'
)


def youtube_embed_html(video_id, size='default'):
    """Return a responsive YouTube embed. size='small' renders a narrower player
    (e.g. for testimonial cards) instead of the full-width default."""
    size_class = ' youtube-embed--small' if size == 'small' else ''
    return (
        f'<div class="youtube-embed{size_class}">'
        f'<iframe src="https://www.youtube-nocookie.com/embed/{video_id}" '
        f'title="YouTube video player" loading="lazy" '
        f'allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" '
        f'referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>'
        f'</div>'
    )


def text_to_html(text, embed_size='default'):
    """Convert plain text with newlines and **bold** markers to HTML paragraphs.
    Consecutive lines starting with "-" become a bulleted list.
    A line containing only a YouTube URL is rendered as an embedded video instead."""
    if not text:
        return ''
    lines = [l.strip() for l in text.split('\n') if l.strip()]
    html_lines = []
    in_list = False
    for line in lines:
        is_item = line.startswith('-') and not line.startswith('--')
        if in_list and not is_item:
            html_lines.append('</ul>')
            in_list = False
        m = YOUTUBE_RE.match(line)
        if m:
            html_lines.append(youtube_embed_html(m.group(1), embed_size))
            continue
        line = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', line)
        if is_item:
            if not in_list:
                html_lines.append('<ul class="text-list">')
                in_list = True
            html_lines.append(f'<li>{line[1:].strip()}</li>')
        else:
            html_lines.append(f'<p>{line}</p>')
    if in_list:
        html_lines.append('</ul>')
    return '\n'.join(html_lines)


def bilingual(row, en_key, es_key, html=False, embed_size='default'):
    en = row.get(en_key, '')
    es = row.get(es_key, '')
    if html:
        en = text_to_html(en, embed_size)
        es = text_to_html(es, embed_size)
    return {'en': en or None, 'es': es or None}


# ---------------------------------------------------------------------------
# Tab processors
# ---------------------------------------------------------------------------

def process_content(rows):
    dicts = rows_to_dicts(rows)
    result = {}
    for row in dicts:
        key = row.get('key', '').strip()
        if not key:
            continue
        en = row.get('en', '')
        es = row.get('es', '')
        # Multi-paragraph fields get HTML wrapping; single-line fields stay as plain text
        html_keys = {'about_bio'}
        if key in html_keys:
            result[key] = {'en': text_to_html(en), 'es': text_to_html(es)}
        else:
            result[key] = {'en': en or None, 'es': es or None}
    return result


def process_services(rows):
    dicts = rows_to_dicts(rows)
    result = []
    for row in dicts:
        key = row.get('key', '').strip()
        if not key:
            continue
        result.append({
            'key':    key,
            'label':  bilingual(row, 'label_en', 'label_es'),
            'title':  bilingual(row, 'title_en', 'title_es'),
            'short':  bilingual(row, 'short_en', 'short_es'),
            'detail': bilingual(row, 'detail_en', 'detail_es', html=True),
        })
    return result


def process_testimonials(rows):
    dicts = rows_to_dicts(rows)
    result = []
    for row in dicts:
        name = row.get('name', '').strip()
        if not name:
            continue
        quote = bilingual(row, 'quote_en', 'quote_es')
        video = {}
        for lang in ('en', 'es'):
            m = YOUTUBE_RE.match((quote.get(lang) or '').strip())
            if m:
                video[lang] = m.group(1)
                quote[lang] = None
        result.append({
            'name':  name,
            'quote': quote,
            'video': video,
        })
    return result


def process_events(rows):
    dicts = rows_to_dicts(rows)
    result = []
    for row in dicts:
        date = row.get('date', '').strip()
        if not date:
            continue
        result.append({
            'date':        date,
            'title':       bilingual(row, 'title_en', 'title_es'),
            'description': bilingual(row, 'description_en', 'description_es'),
            'location':    row.get('location', '') or None,
            'link':        row.get('link', '') or None,
            'link_text':   bilingual(row, 'link_text_en', 'link_text_es'),
        })
    return result


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------

def _esc(text):
    return _html.escape(str(text or ''), quote=True)

def _val(bilingual_dict, lang):
    d = bilingual_dict or {}
    return d.get(lang) or d.get('en' if lang == 'es' else 'es') or ''

def _build_testimonials_html(testimonials, lang):
    items = [
        t for t in testimonials
        if (t.get('quote') or {}).get(lang) or (t.get('video') or {}).get(lang)
    ]
    if not items:
        return ''
    cards = []
    for i, t in enumerate([*items, *items]):
        hidden = ' aria-hidden="true"' if i >= len(items) else ''
        name = _esc(t['name'])
        video_id = (t.get('video') or {}).get(lang)
        if video_id:
            body = youtube_embed_html(video_id, 'small')
        else:
            quote = _esc(t['quote'][lang])
            body = (
                '<span class="testimonial-quote-mark" aria-hidden="true">“</span>\n'
                f'        <p class="testimonial-text">{quote}</p>'
            )
        cards.append(
            f'      <article class="testimonial-card"{hidden}>\n'
            f'        {body}\n'
            f'        <p class="testimonial-name">{name}</p>\n'
            f'      </article>'
        )
    return '\n'.join(cards)

def _parse_faq(text):
    """Split FAQ text into (question, answer) pairs; each question is a line starting with ###."""
    items = []
    for line in (text or '').split('\n'):
        if line.strip().startswith('###'):
            items.append([line.strip().lstrip('#').strip(), []])
        elif items:
            items[-1][1].append(line)
    return [(q, '\n'.join(a)) for q, a in items if q]

def _build_faq_html(faq, lang):
    items = _parse_faq((faq or {}).get(lang)) or _parse_faq(_val(faq, lang))
    parts = []
    for q, a in items:
        parts.append(
            '      <details class="faq-item">\n'
            f'        <summary class="faq-question">{_esc(q)}<span class="faq-icon" aria-hidden="true"></span></summary>\n'
            f'        <div class="faq-answer">{text_to_html(_esc(a))}</div>\n'
            '      </details>'
        )
    return '\n'.join(parts)

def _build_events_html(events):
    cards = []
    for event in events:
        d     = datetime.strptime(event['date'], '%Y-%m-%d')
        day   = d.day
        month = d.strftime('%b').upper()

        title     = event.get('title') or {}
        desc      = event.get('description') or {}
        link_text = event.get('link_text') or {}

        title_en = _esc(_val(title, 'en'))
        title_es = _esc(_val(title, 'es') or _val(title, 'en'))
        desc_en  = _esc(_val(desc, 'en'))
        desc_es  = _esc(_val(desc, 'es') or _val(desc, 'en'))
        lt_en    = _esc(_val(link_text, 'en') or 'Find out more →')
        lt_es    = _esc(_val(link_text, 'es') or 'Más información →')

        location_html = ''
        if event.get('location'):
            loc = _esc(event['location'])
            location_html = (
                '<p class="event-location">'
                '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">'
                '<path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"/>'
                '<circle cx="12" cy="10" r="3"/></svg>'
                f'{loc}</p>'
            )

        link_html = ''
        if event.get('link'):
            href = _esc(event['link'])
            link_html = (
                f'<a href="{href}" target="_blank" rel="noopener noreferrer" class="event-link">'
                f'<span class="lang-en">{lt_en}</span>'
                f'<span class="lang-es">{lt_es}</span>'
                f'</a>'
            )

        desc_html = ''
        if desc_en or desc_es:
            desc_html = f'<p class="lang-en">{desc_en}</p><p class="lang-es">{desc_es}</p>'

        cards.append(
            f'      <article class="event-card">\n'
            f'        <div class="event-date-badge" aria-label="{event["date"]}">\n'
            f'          <span class="event-date-day">{day}</span>\n'
            f'          <span class="event-date-month">{month}</span>\n'
            f'        </div>\n'
            f'        <div class="event-body">\n'
            f'          <h3><span data-en="{title_en}" data-es="{title_es}">{title_en}</span></h3>\n'
            f'          {desc_html}\n'
            f'          {location_html}\n'
            f'          {link_html}\n'
            f'        </div>\n'
            f'      </article>'
        )
    return '\n'.join(cards)

def _filter_upcoming(events):
    today = _date.today()
    upcoming = []
    for e in events:
        if not e.get('date'):
            continue
        try:
            if datetime.strptime(e['date'], '%Y-%m-%d').date() >= today:
                upcoming.append(e)
        except ValueError:
            pass
    return sorted(upcoming, key=lambda e: e['date'])

def _build_tokens(content, services, testimonials, events):
    tokens = {}
    html_content_keys = {'about_bio'}

    for key, val in content.items():
        en = (val or {}).get('en') or ''
        es = (val or {}).get('es') or en
        if key in html_content_keys:
            tokens[f'{key}_en'] = en
            tokens[f'{key}_es'] = es
        else:
            tokens[f'{key}_en'] = _esc(en)
            tokens[f'{key}_es'] = _esc(es)

    hero_title = content.get('hero_title') or {}
    hero_title_en = hero_title.get('en') or ''
    hero_title_es = hero_title.get('es') or hero_title_en
    for suffix, text in (('en', hero_title_en), ('es', hero_title_es)):
        words = text.split()
        move  = words[0]      if words else ''
        being = words[-1]     if len(words) > 1 else ''
        mid   = ' '.join(words[1:-1]) if len(words) > 2 else ''
        tokens[f'hero_title_move_{suffix}']  = _esc(move)
        tokens[f'hero_title_mid_{suffix}']   = _esc(mid)
        tokens[f'hero_title_being_{suffix}'] = _esc(being)

    html_service_fields = {'detail'}
    for svc in services:
        k = svc['key']
        for field in ('label', 'title'):
            tokens[f'{k}_{field}_en'] = _esc(_val(svc.get(field), 'en'))
            tokens[f'{k}_{field}_es'] = _esc(_val(svc.get(field), 'es'))
        # Each line of the short text becomes its own paragraph
        tokens[f'{k}_short_en'] = text_to_html(_esc(_val(svc.get('short'), 'en')))
        tokens[f'{k}_short_es'] = text_to_html(_esc(_val(svc.get('short'), 'es')))
        for field in html_service_fields:
            tokens[f'{k}_{field}_en'] = _val(svc.get(field), 'en')
            tokens[f'{k}_{field}_es'] = _val(svc.get(field), 'es')

    tokens['testimonials_en_html'] = _build_testimonials_html(testimonials, 'en')
    tokens['testimonials_es_html'] = _build_testimonials_html(testimonials, 'es')

    faq = content.get('FAQ')
    tokens['faq_en_html'] = _build_faq_html(faq, 'en')
    tokens['faq_es_html'] = _build_faq_html(faq, 'es')
    tokens['faq_section_style'] = '' if tokens['faq_en_html'] else 'style="display:none"'
    tokens.setdefault('faq_heading_en', 'Frequently Asked Questions')
    tokens.setdefault('faq_heading_es', 'Preguntas frecuentes')

    upcoming = _filter_upcoming(events)
    if upcoming:
        tokens['events_section_style'] = ''
        tokens['events_list_html']     = _build_events_html(upcoming)
    else:
        tokens['events_section_style'] = 'style="display:none"'
        tokens['events_list_html']     = ''

    return tokens

# ---------------------------------------------------------------------------
# Per-language pages, SEO metadata, sitemap and llms.txt
# ---------------------------------------------------------------------------
#
# The template holds both languages: inline strings as data-en/data-es pairs,
# blocks as .lang-en/.lang-es elements. Each language is rendered to its own
# URL (/ and /es/) with only that language's text in it, so search engines and
# LLM crawlers see one clean, correctly labelled page per language, linked by
# hreflang.

SITE_URL = os.environ.get('SITE_URL', 'https://inmapiquerasramos.com').rstrip('/')
LANGS    = ('en', 'es')
PAGES = {
    'en': {'path': '/',    'file': INDEX_FILE,                                 'prefix': ''},
    'es': {'path': '/es/', 'file': os.path.join(SCRIPT_DIR, 'es', 'index.html'), 'prefix': '../'},
}
SITEMAP_FILE = os.path.join(SCRIPT_DIR, 'sitemap.xml')
LLMS_FILE    = os.path.join(SCRIPT_DIR, 'llms.txt')

PERSON_NAME = 'Inma Piqueras Ramos'
SOCIAL_LINKS = [
    'https://www.linkedin.com/in/inma-piqueras-ramos-81144217/',
    'https://www.instagram.com/inma.piqueras.ramos/',
]
OG_IMAGE      = '/images/og-image.jpg'
OG_IMAGE_SIZE = (1200, 630)
PORTRAIT      = '/images/training_and_workshops/inma_teaching.webp'

# Defaults for the <title> and meta description. Add rows with keys
# seo_title / seo_description to the Content tab to override them.
SEO_DEFAULTS = {
    'en': {
        'seo_title': 'Inma Piqueras Ramos | Body-Based Psychotherapist in Valencia & Online',
        'seo_description': (
            'Dance movement psychotherapist in Valencia, Spain and online. Integrative, '
            'body-based therapy for trauma, attachment and change, plus Somatic Body Mapping, '
            'clinical supervision and training. In English and Spanish.'
        ),
        'job_title': 'Dance Movement Psychotherapist, Clinical Supervisor and Trainer',
        'og_locale': 'en_GB',
        'og_image_alt': 'Inma Piqueras Ramos, dance movement psychotherapist in Valencia',
        'language_name': 'English',
        'area_online': 'Online',
        'knows_about': [
            'Dance Movement Psychotherapy', 'Body psychotherapy', 'Trauma', 'Attachment',
            'Somatic Body Mapping', 'Clinical supervision', 'Somatic Experiencing',
            'Internal Family Systems (IFS)', 'Sensorimotor Psychotherapy',
            'Creative arts therapies', 'Burnout',
        ],
    },
    'es': {
        'seo_title': 'Inma Piqueras Ramos | Psicoterapeuta corporal en Valencia y online',
        'seo_description': (
            'Psicoterapeuta y danza movimiento terapeuta en Valencia y online. Terapia corporal '
            'e integradora para trauma, apego y procesos de cambio, Somatic Body Mapping, '
            'supervisión clínica y formación. En español e inglés.'
        ),
        'job_title': 'Psicoterapeuta, danza movimiento terapeuta, supervisora clínica y formadora',
        'og_locale': 'es_ES',
        'og_image_alt': 'Inma Piqueras Ramos, psicoterapeuta y danza movimiento terapeuta en Valencia',
        'language_name': 'Español',
        'area_online': 'Online',
        'knows_about': [
            'Danza Movimiento Terapia', 'Psicoterapia corporal', 'Trauma', 'Apego',
            'Somatic Body Mapping', 'Supervisión clínica', 'Somatic Experiencing',
            'Sistemas de la Familia Interna (IFS)', 'Psicoterapia Sensoriomotriz',
            'Terapias creativas', 'Burnout',
        ],
    },
}

# Where each service lives on the page (anchor ids in index.template.html)
SERVICE_ANCHORS = {'dmp': 'therapy', 'sbm': 'body-mapping',
                   'supervision': 'supervision', 'training': 'training'}

MEMBERSHIPS = [
    {'@type': 'Organization', 'name': 'ADMP UK — Association for Dance Movement Psychotherapy UK',
     'url': 'https://www.admp.org.uk/'},
    {'@type': 'Organization', 'name': 'ADMTE — Asociación Española de Danza Movimiento Terapia',
     'url': 'https://danzamovimientoterapia.com/'},
    {'@type': 'Organization', 'name': "Col·legi Oficial de Treballadors Socials de València"},
]


def _abs(path):
    return SITE_URL + path

def _seo_text(content, key, lang):
    """Sheet value for an SEO key, falling back to SEO_DEFAULTS."""
    val = ((content.get(key) or {}).get(lang) or '').strip()
    return val or SEO_DEFAULTS[lang][key]

def _plain(text):
    """Sheet markdown-ish or HTML text -> plain text (for JSON-LD and llms.txt)."""
    if not text:
        return ''
    t = re.sub(r'<li[^>]*>', '\n- ', text)
    t = re.sub(r'</(p|ul|div|h\d)>|<br\s*/?>', '\n', t)
    t = re.sub(r'<[^>]+>', '', t)
    t = _html.unescape(t).replace('**', '')
    t = re.sub(r'^#+\s*', '', t, flags=re.M)
    lines = [l.strip() for l in t.split('\n')]
    return '\n'.join(l for l in lines if l).strip()

def _md(text):
    """Plain text -> markdown with blank lines between paragraphs (lists kept tight)."""
    out = []
    for line in _plain(text).split('\n'):
        if out and not (line.startswith('- ') and out[-1].startswith('- ')):
            out.append('')
        out.append(line)
    return '\n'.join(out)

def _one_line(text):
    return ' '.join(_plain(text).replace('\n- ', '; ').split())


# ---- localising one page ---------------------------------------------------

def _remove_class_elements(html, cls):
    """Remove every element (with its children) whose class list contains cls."""
    open_re = re.compile(r'<(\w+)\b[^>]*\bclass="(?:[^"]*\s)?' + re.escape(cls) + r'(?:\s[^"]*)?"[^>]*>')
    out, pos = [], 0
    while True:
        m = open_re.search(html, pos)
        if not m:
            break
        tag = m.group(1)
        tag_re = re.compile(r'<(/?)' + tag + r'\b[^>]*>', re.I)
        depth, i = 1, m.end()
        while depth:
            t = tag_re.search(html, i)
            if not t:
                raise ValueError(f'unclosed <{tag}> with class {cls}')
            depth += -1 if t.group(1) else 1
            i = t.end()
        start = m.start()
        line_start = html.rfind('\n', 0, start) + 1
        if not html[line_start:start].strip():      # element starts its own line:
            start = line_start                       # drop the indentation and
            if html[i:i + 1] == '\n':                # the trailing newline too
                i += 1
        out.append(html[pos:start])
        pos = i
    out.append(html[pos:])
    return ''.join(out)

def _drop_class(html, cls):
    def fix(m):
        classes = [c for c in m.group(1).split() if c != cls]
        return f' class="{" ".join(classes)}"' if classes else ''
    return re.sub(r'\s+class="([^"]*)"', fix, html)

_BILINGUAL_RE = re.compile(
    r'<(\w+)([^>]*?)\s+data-en="([^"]*)"\s+data-es="([^"]*)"([^>]*)>(.*?)</\1>', re.S)

def _localise(html, lang, tokens):
    other = 'es' if lang == 'en' else 'en'
    for key, val in tokens.items():
        html = html.replace('{{' + key + '}}', val)
    html = re.sub(r'\{\{[^}]+\}\}', '', html)

    html = _remove_class_elements(html, 'lang-' + other)
    html = _drop_class(html, 'lang-' + lang)
    # data-en/data-es pairs -> plain element in this language
    html = _BILINGUAL_RE.sub(
        lambda m: f'<{m.group(1)}{m.group(2)}{m.group(5)}>'
                  f'{m.group(3) if lang == "en" else m.group(4)}</{m.group(1)}>', html)
    if 'data-en=' in html or 'data-es=' in html:
        raise ValueError('unhandled data-en/data-es attribute left in page')
    # Translated alt text
    if lang == 'es':
        html = re.sub(r'\balt="[^"]*"(\s+)data-alt-es="([^"]*)"', r'alt="\2"', html)
    else:
        html = re.sub(r'\s+data-alt-es="[^"]*"', '', html)

    html = html.replace('<html lang="en">', f'<html lang="{lang}">', 1)
    html = html.replace('<body data-lang="en">', f'<body data-lang="{lang}">', 1)

    prefix = PAGES[lang]['prefix']
    if prefix:  # page lives in a subdirectory: fix relative asset paths
        html = re.sub(r'''(?<=["'])images/''', prefix + 'images/', html)
        html = re.sub(r'(href|src)="((?:config|style)\.css[^"]*|script\.js[^"]*)"',
                      lambda m: f'{m.group(1)}="{prefix}{m.group(2)}"', html)
    return html


# ---- <head> SEO block ------------------------------------------------------

def _json_ld(lang, content, services, events):
    d   = SEO_DEFAULTS[lang]
    url = _abs(PAGES[lang]['path'])
    person_id, practice_id, site_id = _abs('/#person'), _abs('/#practice'), _abs('/#website')

    offers = []
    for svc in services:
        name = _val(svc.get('title'), lang)
        if not name:
            continue
        anchor = SERVICE_ANCHORS.get(svc['key'])
        offers.append({
            '@type': 'Offer',
            'itemOffered': {
                '@type': 'Service',
                'name': name,
                'description': _one_line(_val(svc.get('short'), lang)),
                'url': url + (f'#{anchor}' if anchor else ''),
                'provider': {'@id': practice_id},
                'availableLanguage': ['es', 'en'],
            },
        })

    graph = [
        {
            '@type': 'WebSite', '@id': site_id, 'url': _abs('/'),
            'name': PERSON_NAME, 'inLanguage': list(LANGS),
            'publisher': {'@id': person_id},
        },
        {
            '@type': 'WebPage', '@id': url + '#webpage', 'url': url,
            'name': _seo_text(content, 'seo_title', lang),
            'description': _seo_text(content, 'seo_description', lang),
            'inLanguage': lang, 'isPartOf': {'@id': site_id},
            'about': {'@id': person_id},
            'primaryImageOfPage': _abs(OG_IMAGE),
        },
        {
            '@type': 'Person', '@id': person_id, 'name': PERSON_NAME,
            'jobTitle': d['job_title'],
            'description': _val(content.get('hero_subtitle'), lang),
            'url': _abs('/'), 'image': _abs(PORTRAIT),
            'sameAs': SOCIAL_LINKS,
            'knowsLanguage': ['es', 'en'],
            'knowsAbout': d['knows_about'],
            'memberOf': MEMBERSHIPS,
            'workLocation': {'@type': 'Place', 'name': 'Valencia, Spain',
                             'address': {'@type': 'PostalAddress', 'addressLocality': 'Valencia',
                                         'addressCountry': 'ES'}},
        },
        {
            '@type': 'ProfessionalService', '@id': practice_id,
            'name': PERSON_NAME, 'url': _abs('/'),
            'description': _seo_text(content, 'seo_description', lang),
            'image': _abs(OG_IMAGE), 'logo': _abs('/images/icons/icon-512.png'),
            'founder': {'@id': person_id}, 'employee': {'@id': person_id},
            'address': {'@type': 'PostalAddress', 'addressLocality': 'Valencia',
                        'addressRegion': 'Valencia', 'addressCountry': 'ES'},
            'areaServed': [{'@type': 'City', 'name': 'Valencia'},
                           {'@type': 'City', 'name': 'Godella'},
                           {'@type': 'Country', 'name': 'Spain'}, d['area_online']],
            'availableLanguage': ['Spanish', 'English'],
            'sameAs': SOCIAL_LINKS,
            'hasOfferCatalog': {
                '@type': 'OfferCatalog',
                'name': _val(content.get('services_heading'), lang) or 'Services',
                'itemListElement': offers,
            },
        },
    ]

    faq = _parse_faq((content.get('FAQ') or {}).get(lang)) or _parse_faq(_val(content.get('FAQ'), lang))
    if faq:
        graph.append({
            '@type': 'FAQPage', '@id': url + '#faq', 'inLanguage': lang,
            'mainEntity': [{'@type': 'Question', 'name': q,
                            'acceptedAnswer': {'@type': 'Answer', 'text': _one_line(a)}}
                           for q, a in faq],
        })

    for e in _filter_upcoming(events):
        ev = {'@type': 'Event', 'name': _val(e.get('title'), lang),
              'startDate': e['date'], 'inLanguage': lang,
              'organizer': {'@id': person_id}, 'performer': {'@id': person_id},
              'eventStatus': 'https://schema.org/EventScheduled'}
        if _val(e.get('description'), lang):
            ev['description'] = _val(e.get('description'), lang)
        if e.get('location'):
            ev['location'] = {'@type': 'Place', 'name': e['location'], 'address': e['location']}
        if e.get('link'):
            ev['url'] = e['link']
        graph.append(ev)

    data = json.dumps({'@context': 'https://schema.org', '@graph': graph},
                      ensure_ascii=False, indent=2)
    return data.replace('</', '<\\/')   # never close the <script> early

def _seo_head(lang, content, services, events):
    d     = SEO_DEFAULTS[lang]
    other = 'es' if lang == 'en' else 'en'
    url   = _abs(PAGES[lang]['path'])
    title = _esc(_seo_text(content, 'seo_title', lang))
    desc  = _esc(_seo_text(content, 'seo_description', lang))
    lines = [
        f'<title>{title}</title>',
        f'<meta name="description" content="{desc}" />',
        '<meta name="robots" content="index, follow, max-image-preview:large, max-snippet:-1" />',
        f'<link rel="canonical" href="{url}" />',
        *[f'<link rel="alternate" hreflang="{l}" href="{_abs(PAGES[l]["path"])}" />' for l in LANGS],
        f'<link rel="alternate" hreflang="x-default" href="{_abs("/")}" />',
        '',
        '<!-- Social sharing -->',
        '<meta property="og:type" content="website" />',
        f'<meta property="og:site_name" content="{PERSON_NAME}" />',
        f'<meta property="og:title" content="{title}" />',
        f'<meta property="og:description" content="{desc}" />',
        f'<meta property="og:url" content="{url}" />',
        f'<meta property="og:locale" content="{d["og_locale"]}" />',
        f'<meta property="og:locale:alternate" content="{SEO_DEFAULTS[other]["og_locale"]}" />',
        f'<meta property="og:image" content="{_abs(OG_IMAGE)}" />',
        f'<meta property="og:image:width" content="{OG_IMAGE_SIZE[0]}" />',
        f'<meta property="og:image:height" content="{OG_IMAGE_SIZE[1]}" />',
        f'<meta property="og:image:alt" content="{_esc(d["og_image_alt"])}" />',
        '<meta name="twitter:card" content="summary_large_image" />',
        '',
        '<!-- Structured data: who Inma is, what she offers, FAQ -->',
        '<script type="application/ld+json">',
        _json_ld(lang, content, services, events),
        '</script>',
    ]
    if lang == 'en':
        # Visitors who chose Spanish (or whose browser is Spanish) land on /es/.
        # Only the default URL redirects, so /es/ is always reachable from search.
        lines += [
            '',
            '<script>',
            '  (function () {',
            '    try {',
            "      var saved = localStorage.getItem('lang');",
            "      var browser = (navigator.language || '').slice(0, 2).toLowerCase();",
            "      if ((saved || browser) === 'es') location.replace('/es/' + location.hash);",
            '    } catch (e) {}',
            '  })();',
            '</script>',
        ]
    return '\n  '.join(lines)

def _page_tokens(lang, content, services, events):
    return {
        'seo_head':        _seo_head(lang, content, services, events),
        'lang_en_class':   ' active' if lang == 'en' else '',
        'lang_es_class':   ' active' if lang == 'es' else '',
        'lang_en_current': ' aria-current="page"' if lang == 'en' else '',
        'lang_es_current': ' aria-current="page"' if lang == 'es' else '',
    }


# ---- sitemap.xml and llms.txt ----------------------------------------------

def _render_sitemap():
    def lastmod(lang):
        path = PAGES[lang]['file']
        ts = os.path.getmtime(path) if os.path.exists(path) else datetime.now().timestamp()
        return datetime.fromtimestamp(ts).strftime('%Y-%m-%d')
    alternates = ''.join(
        f'\n    <xhtml:link rel="alternate" hreflang="{l}" href="{_abs(PAGES[l]["path"])}"/>'
        for l in LANGS
    ) + f'\n    <xhtml:link rel="alternate" hreflang="x-default" href="{_abs("/")}"/>'
    urls = ''.join(
        f'  <url>\n    <loc>{_abs(PAGES[l]["path"])}</loc>\n    <lastmod>{lastmod(l)}</lastmod>'
        f'{alternates}\n  </url>\n'
        for l in LANGS
    )
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"\n'
            '        xmlns:xhtml="http://www.w3.org/1999/xhtml">\n'
            f'{urls}</urlset>\n')

LLMS_LABELS = {
    'en': {'services': 'Services', 'about': 'About', 'faq': 'Frequently asked questions',
           'testimonials': 'What clients say', 'events': 'Upcoming events',
           'contact': 'Contact', 'page': 'Full page (English)',
           'contact_lines': [
               'Location: Valencia, Spain. Sessions in person in Valencia and online.',
               'Languages: Spanish and English.',
               'A free 30-minute initial consultation is offered.',
           ],
           'form': 'Contact form'},
    'es': {'services': 'Servicios', 'about': 'Sobre mí', 'faq': 'Preguntas frecuentes',
           'testimonials': 'Lo que dicen las personas que acompaño', 'events': 'Próximos eventos',
           'contact': 'Contacto', 'page': 'Página completa (español)',
           'contact_lines': [
               'Ubicación: Valencia, España. Sesiones presenciales en Valencia y online.',
               'Idiomas: español e inglés.',
               'Se ofrece una consulta inicial gratuita de 30 minutos.',
           ],
           'form': 'Formulario de contacto'},
}

def _llms_section(lang, content, services, testimonials, events):
    L   = LLMS_LABELS[lang]
    url = _abs(PAGES[lang]['path'])
    out = [f'## {L["services"]}', '']
    for svc in services:
        name = _val(svc.get('title'), lang)
        if not name:
            continue
        anchor = SERVICE_ANCHORS.get(svc['key'])
        out.append(f'### [{name}]({url}{"#" + anchor if anchor else ""})')
        out.append('')
        for part in (_val(svc.get('short'), lang), _val(svc.get('detail'), lang)):
            if _plain(part):
                out += [_md(part), '']

    bio = _plain(_val(content.get('about_bio'), lang))
    if bio:
        out += [f'## {L["about"]}', '', _md(_val(content.get('about_bio'), lang)), '']

    faq = _parse_faq((content.get('FAQ') or {}).get(lang)) or _parse_faq(_val(content.get('FAQ'), lang))
    if faq:
        out += [f'## {L["faq"]}', '']
        for q, a in faq:
            out += [f'### {q}', '', _md(a), '']

    quotes = [(t['name'], (t.get('quote') or {}).get(lang)) for t in testimonials]
    quotes = [(n, q) for n, q in quotes if q]
    if quotes:
        out += [f'## {L["testimonials"]}', '']
        out += [f'> {" ".join(q.split())}\n> — {n}\n' for n, q in quotes]

    upcoming = _filter_upcoming(events)
    if upcoming:
        out += [f'## {L["events"]}', '']
        for e in upcoming:
            line = f'- {e["date"]}: {_val(e.get("title"), lang)}'
            if e.get('location'):
                line += f' ({e["location"]})'
            if e.get('link'):
                line += f' — {e["link"]}'
            out.append(line)
        out.append('')

    out += [f'## {L["contact"]}', '', *[f'- {l}' for l in L['contact_lines']],
            f'- [{L["form"]}]({url}#contact)',
            *[f'- {link}' for link in SOCIAL_LINKS], '']
    return out

def _render_llms_txt(content, services, testimonials, events):
    out = [
        f'# {PERSON_NAME}',
        '',
        f'> {SEO_DEFAULTS["en"]["seo_description"]}',
        '',
        f'{PERSON_NAME} is a registered Dance Movement Psychotherapist, clinical supervisor and '
        'trainer based in Valencia, Spain, working in person and online in Spanish and English. '
        f'{_val(content.get("hero_subtitle"), "en")}',
        '',
        f'- [{LLMS_LABELS["en"]["page"]}]({_abs(PAGES["en"]["path"])})',
        f'- [{LLMS_LABELS["es"]["page"]}]({_abs(PAGES["es"]["path"])})',
        '',
    ]
    out += _llms_section('en', content, services, testimonials, events)
    out += ['---', '', '# En español', '',
            f'> {SEO_DEFAULTS["es"]["seo_description"]}', '']
    out += _llms_section('es', content, services, testimonials, events)
    return '\n'.join(out).rstrip() + '\n'


def _write_if_changed(path, text):
    """Write atomically, but leave the file (and its mtime) alone if unchanged,
    so Last-Modified / sitemap lastmod only move when content really changes."""
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            if f.read() == text:
                print(f'  unchanged {os.path.relpath(path, SCRIPT_DIR)}')
                return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(tmp, path)
    print(f'  wrote {os.path.relpath(path, SCRIPT_DIR)}')


def render_html(content, services, testimonials, events):
    if not os.path.exists(TEMPLATE_FILE):
        print(f'  WARN: {TEMPLATE_FILE} not found — skipping HTML render')
        return
    with open(TEMPLATE_FILE, encoding='utf-8') as f:
        template = f.read()
    tokens = _build_tokens(content, services, testimonials, events)
    for lang in LANGS:
        page_tokens = {**tokens, **_page_tokens(lang, content, services, events)}
        _write_if_changed(PAGES[lang]['file'], _localise(template, lang, page_tokens))
    _write_if_changed(SITEMAP_FILE, _render_sitemap())
    _write_if_changed(LLMS_FILE, _render_llms_txt(content, services, testimonials, events))


# ---------------------------------------------------------------------------
# File writing
# ---------------------------------------------------------------------------

def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)  # atomic on POSIX — readers never see a partial file
    print(f'  wrote {os.path.relpath(path, SCRIPT_DIR)}')


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

# urllib.request.quote lives here in Python 3
import urllib.parse
urllib.request.quote = urllib.parse.quote


def main():
    print(f'[{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}] syncing from Google Sheets...')

    sheet_id, api_key = load_config()

    tabs = {
        'Content':      process_content,
        'Services':     process_services,
        'Testimonials': process_testimonials,
        'Events':       process_events,
    }

    outputs = {}
    for tab_name, processor in tabs.items():
        rows = fetch_tab(sheet_id, api_key, tab_name)
        outputs[tab_name] = processor(rows)

    write_json(os.path.join(DATA_DIR, 'content.json'),      outputs['Content'])
    write_json(os.path.join(DATA_DIR, 'services.json'),     outputs['Services'])
    write_json(os.path.join(DATA_DIR, 'testimonials.json'), outputs['Testimonials'])
    write_json(EVENTS_FILE,                                  outputs['Events'])

    render_html(outputs['Content'], outputs['Services'], outputs['Testimonials'], outputs['Events'])

    print('done.')


def _load_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


if __name__ == '__main__':
    if '--render-only' in sys.argv:
        print(f'[{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}] rendering HTML from existing JSON...')
        render_html(
            _load_json(os.path.join(DATA_DIR, 'content.json')),
            _load_json(os.path.join(DATA_DIR, 'services.json')),
            _load_json(os.path.join(DATA_DIR, 'testimonials.json')),
            _load_json(EVENTS_FILE),
        )
        print('done.')
    else:
        main()
