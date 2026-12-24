"""
Discovery Engine — Dual-Heuristic Raw Data Cleaner
Specialized cleaning passes for Tech Crawler Markdown and Waterfall Scraper HTML.
Optimized for the Homepage Scrape Invariant.
"""
import json as _json
import re
from typing import Tuple, List, Optional
from bs4 import BeautifulSoup

# ==========================================
# 1. TECH CRAWLER (TC) MARKDOWN CLEANER
# ==========================================

RE_BASE64 = re.compile(r'data:image\/[a-zA-Z]+;base64,[A-Za-z0-9+/=]+')
# Linear-time bounded negated-class patterns (eliminates O(N^3) / O(N^2) ReDoS backtracking)
RE_MD_IMAGE = re.compile(r'!\[[^\[\]\n]{0,300}\]\([^()\n]{0,1000}\)')
RE_SVG = re.compile(r'<svg[\s\S]*?<\/svg>', re.IGNORECASE)
RE_SCRIPTS = re.compile(r'<(script|style|noscript)[\s\S]*?<\/\1>', re.IGNORECASE)
RE_HTML_COMMENTS = re.compile(r'<!--[\s\S]*?-->')

# Transform [Anchor Text](URL) -> Anchor Text (bounded negated classes prevent quadratic backtracking)
RE_MD_LINKS_HTTP = re.compile(r'\[([^\[\]\n]{1,500})\]\(https?:\/\/[^\)\n]{1,2000}\)')
RE_MD_LINKS_NULL = re.compile(r'\[([^\[\]\n]{1,500})\]\(null\)')
RE_MD_LINKS_REL = re.compile(r'\[([^\[\]\n]{1,500})\]\(\/[^\)\n]{0,1000}\)')

# Country phone picker dumps: - [+1(USA)] - [+44(UK)]...
RE_PHONE_PICKERS = re.compile(r'(?:-\s*\+\d{1,4}\([^\)]+\)\s*){4,}')

# Review and testimonial carousels
RE_REVIEWS_STARS = re.compile(
    r'(?:\d\.?\d?\s*(?:\/|out of)\s*5\s*stars?|[★⭐]{3,5})[\s\S]{0,300}?(?:Highly recommend|great service|Verified Purchase|satisfaction guaranteed)',
    re.IGNORECASE
)
RE_REVIEWS_BLOCK = re.compile(
    r'(?:Customer Reviews?|What our clients say|Testimonials)[\s\S]{0,1500}?(?:View all reviews|Leave a review|Read more)',
    re.IGNORECASE
)

# Cookie / GDPR consent banners
RE_COOKIE_BANNER = re.compile(
    r'(?:We use cookies|This website uses cookies|By clicking [^\n]{0,30}Accept|Cookie Policy|Manage Cookies)[^\n\.]{0,250}\.?',
    re.IGNORECASE
)

# Footer legal text (matched in second half of text)
RE_LEGAL_COPYRIGHT = re.compile(
    r'(?:Copyright|©|\(c\))\s*\d{4}[^\n]{0,150}',
    re.IGNORECASE
)
RE_ALL_RIGHTS_RESERVED = re.compile(r'All [Rr]ights [Rr]eserved\.?', re.IGNORECASE)
RE_LEGAL_LINKS = re.compile(
    r'(?:Privacy Policy|Terms of (?:Service|Use)|Terms & Conditions|Cookie Settings)\s*(?:\|\s*)?',
    re.IGNORECASE
)
RE_SOCIAL_LINKS = re.compile(
    r'(?:Follow us on|Connect with us):?\s*(?:Facebook|Twitter|LinkedIn|Instagram|YouTube|TikTok)?',
    re.IGNORECASE
)

def strip_tc_header_nav(text: str) -> str:
    """
    Strips top homepage navigation menus that appear before the main hero/headline.
    Identifies pure link list bullets (* [About](...), * [Contact](...)) at the top of the body.
    """
    frontmatter = ""
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            frontmatter = f"---{parts[1]}---\n\n"
            body = parts[2]

    lines = body.splitlines()
    body_lines = []
    in_header_nav = True

    for idx, line in enumerate(lines):
        line_s = line.strip()
        if not line_s:
            if not in_header_nav:
                body_lines.append(line)
            continue

        if in_header_nav and idx < 30:
            is_nav_bullet = bool(
                re.match(r'^[\*\-\+]\s*\[[^\[\]\n]{0,120}\]', line_s)
                or re.match(r'^\[[^\[\]\n]{0,120}\]\([^()\n]{0,300}\)$', line_s)
            )
            is_nav_keyword = len(line_s) < 40 and any(k in line_s.lower() for k in [
                'skip to content', 'toggle navigation', 'menu', 'sign in', 'log in', 'cart', 'my account'
            ])
            if (is_nav_bullet and len(line_s) < 80) or is_nav_keyword:
                continue

            if line_s.startswith('# ') or len(line_s) > 60:
                in_header_nav = False

        body_lines.append(line)

    return frontmatter + "\n".join(body_lines)

def clean_tc_markdown(text: str) -> str:
    """
    Cleans Tech Crawler markdown text.
    Preserves all company descriptions, offerings, and product titles while stripping
    header navigation menus, URL paths, images, SVGs, review carousels, cookie notices, and footer sitemaps.
    """
    if not text or not isinstance(text, str):
        return ""

    t = text
    # 1. Base64 & Media (fast substring guards skip regex engines when tags are absent)
    if "base64," in t:
        t = RE_BASE64.sub('', t)
    if "![" in t:
        t = RE_MD_IMAGE.sub('', t)
    low_check = t.lower() if "<" in t else ""
    if "</svg>" in low_check:
        t = RE_SVG.sub('', t)
    if "</script>" in low_check or "</style>" in low_check or "</noscript>" in low_check:
        t = RE_SCRIPTS.sub('', t)
    if "-->" in t and "<!--" in t:
        t = RE_HTML_COMMENTS.sub('', t)

    # 2. Strip homepage header navigation menu
    t = strip_tc_header_nav(t)

    # 3. Markdown link targets -> anchor text
    if "](" in t:
        t = RE_MD_LINKS_HTTP.sub(r'\1', t)
        t = RE_MD_LINKS_NULL.sub(r'\1', t)
        t = RE_MD_LINKS_REL.sub(r'\1', t)

    # 4. Country phone trees
    t = RE_PHONE_PICKERS.sub('', t)

    # 5. Review / Testimonial carousels
    t = RE_REVIEWS_STARS.sub('', t)
    t = RE_REVIEWS_BLOCK.sub('', t)

    # 6. Cookie consent
    t = RE_COOKIE_BANNER.sub('', t)

    # 7. Tail legal anchors and sitemaps (in second half of text)
    halfway = len(t) // 2
    head = t[:halfway]
    tail = t[halfway:]
    tail = RE_LEGAL_COPYRIGHT.sub('', tail)
    tail = RE_ALL_RIGHTS_RESERVED.sub('', tail)
    tail = RE_LEGAL_LINKS.sub('', tail)
    tail = RE_SOCIAL_LINKS.sub('', tail)
    t = head + tail

    # 8. Normalize whitespace
    t = re.sub(r'(\n\s*){3,}', '\n\n', t)
    t = re.sub(r'[ \t]{2,}', ' ', t)
    return t.strip()


# ===============================================
# 2. WATERFALL SCRAPER (WF) DOM & TEXT CLEANER
# ===============================================

WF_NOISE_CLASSES = re.compile(
    r"(?:^|[\s_-])(?:cookie(?:s|[-_]?banner|[-_]?consent|[-_]?notice|[-_]?popup)?|gdpr|consent[-_]?banner|promo[-_]?banner|navbar|nav[-_]?menu|mobile[-_]?menu|cart[-_]?drawer|social[-_]?share|sidebar|widget[-_]?area|site[-_]?footer|page[-_]?footer|newsletter|subscribe|advertisement|ad[-_]?slot|popup[-_]?modal)(?:$|[\s_-])",
    re.IGNORECASE,
)

_SAFE_CONTENT_CLASS_TOKENS = (
    "elementor-widget",
    "hero-banner",
    "page-header",
    "entry-content",
    "site-content",
    "main-content",
    "article-body",
    "page-content",
)

RE_WF_SPINNERS = re.compile(r'(?:Cargando|Loading)\s*\d{1,3}%', re.IGNORECASE)
RE_WF_UI_ARTIFACTS = re.compile(
    r'(?:Skip to (?:main )?content|Toggle navigation|Click to enlarge|Search here\.{0,3}|Search our site)',
    re.IGNORECASE
)
RE_WF_CART = re.compile(
    r'(?:Shopping Cart|My Cart|Cart:\s*\d+\s*items?|Checkout|View Cart)',
    re.IGNORECASE
)


def extract_head_metadata_text(soup: BeautifulSoup) -> str:
    """Extract title, meta descriptions, and JSON-LD company descriptions as fallback text (single-pass)."""
    parts = []
    try:
        head = soup.head or soup
        if head.title and head.title.string:
            t = head.title.string.strip()
            if t:
                parts.append(t)
        target_names = {"description", "twitter:description"}
        for tag in head.find_all("meta"):
            attrs = tag.attrs
            if not attrs:
                continue
            name_val = str(attrs.get("name") or "").lower()
            prop_val = str(attrs.get("property") or "").lower()
            if name_val in target_names or prop_val == "og:description":
                content = attrs.get("content")
                if content:
                    parts.append(str(content).strip())
        for ld_tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
            raw_ld = ld_tag.string or ld_tag.get_text() or ""
            if raw_ld and '"description"' in raw_ld.lower():
                try:
                    obj = _json.loads(raw_ld)
                    objs = obj if isinstance(obj, list) else [obj]
                    for item in objs:
                        if isinstance(item, dict):
                            for k in ("name", "description"):
                                v = item.get(k)
                                if isinstance(v, str) and v.strip():
                                    parts.append(v.strip())
                except Exception:
                    pass
    except Exception:
        pass
    # Deduplicate preserving order
    seen = set()
    uniq = []
    for p in parts:
        pl = p.lower()
        if pl not in seen and len(p) > 2:
            seen.add(pl)
            uniq.append(p)
    return " ".join(uniq)


def clean_waterfall_html_dom(soup: BeautifulSoup) -> None:
    """
    In-place decomposition of boilerplate DOM elements in Waterfall Scraper HTML.
    Removes semantic noise tags and non-semantic noise containers (by class/id/role)
    while preserving Elementor/hero content blocks and <main>/<article>/<body>.
    """
    # 1. Semantic noise tags (intentionally removed ONLY on cleaned copy for SD/LD,
    #    while untouched raw_html is retained separately for Company Data Points extraction)
    for tag in soup(["script", "style", "noscript", "header", "footer", "nav", "svg", "canvas", "form", "iframe", "video", "audio"]):
        tag.decompose()

    # 2. Noise containers by class and id (fast attribute check skips non-classed/decomposed nodes)
    noise_elements = []
    _protected_tags = {"main", "article", "body", "html"}
    for el in soup.find_all(True):
        attrs = getattr(el, "attrs", None)
        if not attrs or el.name in _protected_tags:
            continue
        raw_cls = attrs.get("class")
        el_id = attrs.get("id")
        if not raw_cls and not el_id:
            continue
        classes = " ".join(raw_cls) if isinstance(raw_cls, list) else str(raw_cls or "")
        combined = f"{classes} {el_id or ''}".strip()
        if not combined:
            continue
        low = combined.lower()
        if any(safe_tok in low for safe_tok in _SAFE_CONTENT_CLASS_TOKENS):
            continue
        if WF_NOISE_CLASSES.search(combined):
            noise_elements.append(el)
    for el in noise_elements:
        try:
            if getattr(el, "attrs", None) is not None:
                el.decompose()
        except Exception:
            pass

def clean_waterfall_text(text: str) -> str:
    """Post-extraction text filtering for Waterfall Scraper output."""
    if not text:
        return ""
    t = text
    t = RE_WF_SPINNERS.sub('', t)
    t = RE_WF_UI_ARTIFACTS.sub('', t)
    t = RE_WF_CART.sub('', t)

    halfway = len(t) // 2
    head = t[:halfway]
    tail = t[halfway:]
    tail = RE_LEGAL_COPYRIGHT.sub('', tail)
    tail = RE_ALL_RIGHTS_RESERVED.sub('', tail)
    tail = RE_LEGAL_LINKS.sub('', tail)
    t = head + tail
    return re.sub(r'\s{2,}', ' ', t).strip()
