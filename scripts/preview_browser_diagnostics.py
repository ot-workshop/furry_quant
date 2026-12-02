"""Trace synthetic browser requests and resize or focus events on diagnostic runners."""

import json
from urllib.parse import urlsplit

from playwright.sync_api import Browser, BrowserContext


def watch(page):
    def api_request(request):
        path = urlsplit(request.url).path
        if not path.startswith("/api/"):
            return
        print(f"BROWSER request {request.method} {path}", flush=True)

    def api_response(response):
        path = urlsplit(response.url).path
        if not path.startswith("/api/"):
            return
        print(f"BROWSER response {response.status} {response.request.method} {path}", flush=True)

    def request_failed(request):
        path = urlsplit(request.url).path
        if path.startswith("/api/"):
            print(f"BROWSER failed {request.method} {path} {request.failure}", flush=True)

    page.on("request", api_request)
    page.on("response", api_response)
    page.on("requestfailed", request_failed)
    page.on("pageerror", lambda error: print(f"BROWSER pageerror {error}", flush=True))
    page.on(
        "console",
        lambda message: print(message.text, flush=True) if message.text.startswith("BROWSER ") else None,
    )
    page.add_init_script("""(() => {
      const describe = el => el && {
        tag: el.tagName,
        text: (el.textContent ?? '').trim().slice(0, 45),
        disabled: el.matches(':disabled'),
        loading: el.classList.contains('ant-btn-loading'),
      };
      const report = (name, event) => console.log('BROWSER ' + JSON.stringify({
        name, key: event?.key, target: describe(event?.target), active: describe(document.activeElement),
        widths: [innerWidth, document.documentElement?.scrollWidth],
        cards: [...document.querySelectorAll('.forward-page .ant-card')]
          .filter(card => card.scrollWidth > card.clientWidth + 1)
          .map(card => [card.querySelector('.ant-card-head-title')?.textContent, card.clientWidth, card.scrollWidth]),
      }));
      for (const name of ['focusin', 'click', 'keydown']) {
        addEventListener(name, event => report(name, event), true);
      }
      let last = '';
      new MutationObserver(() => {
        const cards = [...document.querySelectorAll('.forward-page .ant-card')]
          .filter(card => card.scrollWidth > card.clientWidth + 1)
          .map(card => [card.clientWidth, card.scrollWidth]);
        const key = JSON.stringify(cards);
        if (key !== last && (cards.length || last)) report('layout');
        last = key === '[]' ? '' : key;
      }).observe(document, {subtree: true, childList: true, attributes: true});
    })()""")


def pytest_configure():
    new_page = Browser.new_page
    new_context = Browser.new_context
    close = BrowserContext.close

    def traced_page(self, *args, **kwargs):
        page = new_page(self, *args, **kwargs)
        watch(page)
        return page

    def traced_context(self, *args, **kwargs):
        context = new_context(self, *args, **kwargs)
        context.on("page", watch)
        return context

    def traced_close(self, *args, **kwargs):
        for page in self.pages:
            if not page.is_closed():
                try:
                    state = page.evaluate("""() => ({
                      active: document.activeElement?.outerHTML.slice(0, 350),
                      cards: [...document.querySelectorAll('.forward-page .ant-card')]
                        .map(card => [card.clientWidth, card.scrollWidth]),
                    })""")
                    print(f"BROWSER before-context-close {json.dumps(state, ensure_ascii=False)}", flush=True)
                except Exception as error:
                    print(f"BROWSER close state unavailable {error}", flush=True)
        return close(self, *args, **kwargs)

    Browser.new_context = traced_context
    Browser.new_page = traced_page
    BrowserContext.close = traced_close
