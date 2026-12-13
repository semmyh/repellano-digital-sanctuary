"""
The Mutual Service Level Agreements (Part 14): three sections. The text lives here, on the server, and is handed out only to a member who has
unlocked that section, exactly like content.py does for the Corporate Portal.
"""
SECTIONS = [
    {"slug": "resource", "title": "How We Resource You", "html": (
        '<ol class="path">'
        "<li>A <b>$10 (1,000 cents) starter loan</b> (seed capital) from the company for trading, against your own $10 security deposit held in escrow by a third party.</li>"
        "<li>A full step-by-step guide on how to open your own trading account with one of our FX brokers.</li>"
        "<li>A best-in-class, state-of-the-art, AI-driven <b>automated forex trading system</b> that trades for you.</li>"
        "<li>A humble and caring physical <b>Client Support Desk</b> to provide extra guidance where needed.</li>"
        "</ol>")},
    {"slug": "promise", "title": "Our Promise To You", "html": (
        '<ol class="path">'
        "<li>A target equity balance of <b>$375</b> in your own trading account, only at the starter trader stage (FSSO1).</li>"
        "<li>Your <b>$150</b> share of the balance, which you are free to walk away with or use, in part or in full, to advance in the RDS.</li>"
        "<li>We stay with you until we give you that promised $150.</li>"
        "<li>We return your $10 security deposit to you at the same time.</li>"
        "<li>You have the opportunity to explore other FSSOs to solve specific financial needs.</li>"
        "</ol>")},
    {"slug": "expect", "title": "Expectations From You", "html": (
        '<ol class="path">'
        "<li><b>Sheer honesty.</b> Do not attempt to deceive the system in any way.</li>"
        "<li>Prompt payment of our company's share of the balance when requested.</li>"
        "<li>Prompt payment of the other fees we help you make, which you pay in arrears when requested.</li>"
        "<li>Follow clear instructions, the terms and conditions.</li>"
        "</ol>"
        '<h2 style="margin-top:26px">Our advice to you</h2>'
        '<ol class="path">'
        "<li>Spend the gifted cash/loan according to the purpose of your chosen FSSO, and decide wisely what to do with the net balance you keep.</li>"
        "<li>Choose your FSSO smartly and according to your most pressing need, not just what you want. Do not choose in a hurry.</li>"
        "<li>Always remember that the cash is a gifted loan given to you, and RNL will never ask for it back.</li>"
        "</ol>")},
]
TOTAL = len(SECTIONS)
