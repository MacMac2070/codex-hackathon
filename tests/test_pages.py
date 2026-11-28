"""HTML pages: the features without a tab of their own must be one tap from More."""


def test_more_page_links_to_the_loan_tools(client):
    for lang, title in (("en", "Loan readiness"), ("th", "ความพร้อมขอสินเชื่อ")):
        html = client.get(f"/more?lang={lang}").text
        assert title in html
        for href in ("/chat?do=readiness", "/chat?do=statement", "/consent", "/passport"):
            assert f'href="{href}' in html


def test_chat_has_the_muse_composer_and_live_status(client):
    for lang, online in (("en", "Online"), ("th", "ออนไลน์")):
        html = client.get(f"/chat?lang={lang}").text
        # + | Message | mic, and the + sheet that holds every action
        for element_id in ("composer-plus", "composer-text", "composer-mic", "sheet", "sheet-list"):
            assert f'id="{element_id}"' in html
        # The assistant's name says what it is doing, and opens its activity log
        assert 'id="live-status"' in html and online in html
        assert 'href="/activity' in html
        assert "css/muse.css" in html
