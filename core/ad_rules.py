"""Extra ad rules of the in-app browser, per site (pure Python: no Kivy, no network, no Build).

BrowserHelper already blocks the known ad networks on every site. Here are the rules of ONE site only, found
with a Full page export of that site: hosts whose requests are not made while that site is shown (scripts,
frames, images ... never the page itself, so a link to such a host still opens) and CSS selectors of boxes
that are hidden. ``apply(br)`` sends them to the helper (Browser.set_extra_ads; an older APK ignores it).
To add a site: one entry in SITE_HOSTS and/or SITE_CSS. Changing this file needs no Build.
"""
import json

# site -> hosts (and their sub-hosts) that are not requested while a page of that site is shown
SITE_HOSTS = {
    "dlpsgame.com": (
        "acscdn.com",               # aclib.js: the ad network script of the page head
        "rapidadexchange.com",
        "ukankingwithea.com",       # ad fetches made by that script
        "a-ads.com",                # the 728x90 banner frame
        "clk.sh",                   # full-page-script.js: turns the page's links into money links
        "google-analytics.com",
        "googletagmanager.com",
        "cloudflareinsights.com",
    ),
}

# site -> CSS selectors hidden on its pages
SITE_CSS = {
    "dlpsgame.com": (
        "iframe[data-aa]",
        'iframe[src*="a-ads.com"]',
        ".a-single.a-6",
    ),
}


def rules_text():
    """One line per site: ``site=host1,host2`` (what BrowserHelper.setExtraAds reads)."""
    return "\n".join("%s=%s" % (site, ",".join(hosts)) for site, hosts in sorted(SITE_HOSTS.items()) if hosts)


def page_js():
    """JavaScript run after a page is loaded: hides the CSS selectors of the site shown (empty = nothing to do)."""
    data = {site: ",".join(sels) for site, sels in SITE_CSS.items() if sels}
    if not data:
        return ""
    js = ("(function(){try{var R=__RULES__;var h=location.hostname.toLowerCase();for(var d in R){"
          "if(h===d||h.endsWith('.'+d)){if(document.getElementById('__ytbAdCss'))return;"
          "var s=document.createElement('style');s.id='__ytbAdCss';s.textContent=R[d]+'{display:none!important}';"
          "(document.head||document.documentElement).appendChild(s)}}}catch(e){}})()")
    return js.replace("__RULES__", json.dumps(data))


def apply(br):
    """Sends the rules to the helper (once per value); False when the helper has no such method."""
    return bool(br.set_extra_ads(rules_text(), page_js()))
