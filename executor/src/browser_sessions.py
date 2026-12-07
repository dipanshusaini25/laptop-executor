"""Stable tab identities and purpose-based reuse within the controlled browser only."""
from __future__ import annotations
import json
from pathlib import Path
import uuid
from urllib.parse import urlparse, quote
from platform_support import runtime_dir


def site_key(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError("A valid http or https URL is required")
    host = parsed.hostname.lower()
    if host in {"youtube.com","www.youtube.com","music.youtube.com","m.youtube.com"}:
        return "music"
    if host in {"hpanel.hostinger.com","auth.hostinger.com","www.hostinger.com","hostinger.com"}:
        return "hostinger"
    return "site:"+host


class TabRegistry:
    def __init__(self, path=None):
        self.path = Path(path) if path else runtime_dir()/"tab_sessions.json"
        self.pages = {}
        self.targets = {}
        self.purposes = {}
        try:
            data = json.loads(self.path.read_text())
            self.purposes = data.get("purposes", {})
        except (OSError, ValueError):
            pass

    def save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"purposes":self.purposes},indent=2))
        temporary.replace(self.path)

    async def tab_id(self, page):
        for target, existing in self.pages.items():
            if existing is page:
                return target
        session = await page.context.new_cdp_session(page)
        try:
            info = await session.send("Target.getTargetInfo")
            target = info["targetInfo"]["targetId"]
        finally:
            await session.detach()
        self.pages[target] = page
        return target

    async def reconcile(self, context):
        live = set()
        for page in context.pages:
            if not page.is_closed():
                live.add(await self.tab_id(page))
        self.pages = {k:v for k,v in self.pages.items() if k in live}
        self.purposes = {k:v for k,v in self.purposes.items() if v in live}

    async def select(self, context, url, *, purpose=None, tab_id=None, force_new=False):
        purpose = purpose or site_key(url)
        if len(purpose)>80:
            raise ValueError("Tab purpose is too long")
        await self.reconcile(context)
        page = None
        if tab_id:
            page = self.pages.get(tab_id)
            if page is None:
                raise ValueError("STALE_TAB: the requested tab is no longer open; list tabs again")
        elif not force_new:
            page = self.pages.get(self.purposes.get(purpose))
            if page is None:
                candidates=[]
                for current in context.pages:
                    try:
                        target=await self.tab_id(current)
                        reserved=any(k!=purpose and v==target for k,v in self.purposes.items())
                        if not reserved and site_key(current.url)==site_key(url): candidates.append(current)
                    except ValueError:
                        pass
                if len(candidates)==1:
                    page=candidates[0]
                elif len(candidates)>1:
                    # Multiple user tabs must not be chosen arbitrarily.
                    ids=[await self.tab_id(p) for p in candidates]
                    raise ValueError("AMBIGUOUS_TABS: choose a tab_id from "+", ".join(ids))
        reused = page is not None
        if page is None:
            blanks=[p for p in context.pages if not p.is_closed() and p.url in ("about:blank","edge://newtab/","chrome://newtab/")]
            page = blanks[0] if len(blanks)==1 and not force_new else await context.new_page()
        target = await self.tab_id(page)
        self.purposes[purpose] = target
        self.save()
        return page, {"tab_id":target,"purpose":purpose,"reused":reused}

    async def tabs(self, context, current):
        await self.reconcile(context)
        result=[]
        for index,page in enumerate(context.pages):
            target=await self.tab_id(page)
            result.append({"index":index,"tab_id":target,"title":(await page.title())[:200],
                           "url":page.url,"active":page is current,
                           "purposes":[k for k,v in self.purposes.items() if v==target]})
        return result

    async def switch(self, context, target):
        await self.reconcile(context)
        page=self.pages.get(target)
        if page is None:
            raise ValueError("STALE_TAB: the requested tab is closed")
        await page.bring_to_front()
        return page


TABS = TabRegistry()


async def music_search(context, query):
    url="https://www.youtube.com/results?search_query="+quote(query)
    page,info=await TABS.select(context,url,purpose="music")
    if page.url != url:
        await page.goto(url,wait_until="domcontentloaded",timeout=20000)
    await page.bring_to_front()
    links=page.locator('ytd-video-renderer a#video-title')
    await links.first.wait_for(state="visible",timeout=12000)
    matches=[]
    for index in range(min(await links.count(),5)):
        link=links.nth(index)
        href=await link.get_attribute("href")
        if href and href.startswith("/watch?"):
            matches.append({"title":(await link.inner_text()).strip()[:200],"url":"https://www.youtube.com"+href})
    return page,{"ok":True,**info,"matches":matches,"playing":False}


async def music_play(context, url):
    parsed=urlparse(url)
    if parsed.scheme!="https" or parsed.hostname not in {"www.youtube.com","youtube.com","music.youtube.com"} or parsed.path!="/watch":
        raise ValueError("Choose an https YouTube watch URL from the search results")
    page,info=await TABS.select(context,url,purpose="music")
    if page.url!=url:
        await page.goto(url,wait_until="domcontentloaded",timeout=20000)
    await page.bring_to_front()
    video=page.locator("video").first
    await video.wait_for(state="visible",timeout=12000)
    state=await video.evaluate("el => ({paused:el.paused,ended:el.ended,current_time:el.currentTime})")
    if state["paused"]:
        control=page.locator("button.ytp-play-button").first
        if await control.is_visible():
            await control.click(timeout=3000)
            await page.wait_for_function("(() => {const v=document.querySelector('video');return v && !v.paused})()",timeout=5000)
    state=await video.evaluate("el => ({paused:el.paused,ended:el.ended,current_time:el.currentTime})")
    ad=await page.locator(".ad-showing").count()>0
    return page,{"ok":True,**info,"url":page.url,"title":await page.title(),
                 "playing":not state["paused"],"ad_playing":ad,**state}
