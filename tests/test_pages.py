"""HTML pages: the features without a tab of their own must be one tap from More."""


def test_more_page_links_to_the_loan_tools(client):
    for lang, title in (("en", "Loan readiness"), ("th", "ความพร้อมขอสินเชื่อ")):
        html = client.get(f"/more?lang={lang}").text
        assert title in html
        for href in ("/chat?do=readiness", "/chat?do=statement", "/consent", "/passport"):
            assert f'href="{href}' in html
