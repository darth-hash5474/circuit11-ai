"""Step-by-step instructions for adding the chat bubble, one set per website builder.

The launch panel shows these on screen ("I'll paste it in myself") and the same text is emailed
("Email me the instructions"), so the two never disagree. Builders rename their menus now and
then, which is why every guide ends with the plain fallback: paste it just before </body>.
"""

PLATFORMS: list[dict] = [
    {
        "id": "wordpress", "name": "WordPress",
        "steps": [
            "Log in to your WordPress dashboard.",
            "Go to Plugins > Add New, search for \"WPCode\", then install and activate it.",
            "Go to Code Snippets > Header & Footer.",
            "Paste the code into the Footer box.",
            "Press Save Changes.",
        ],
        "note": "On WordPress.com, adding code needs the Business plan or higher.",
    },
    {
        "id": "wix", "name": "Wix",
        "steps": [
            "Open your site's dashboard and go to Settings.",
            "Under Advanced (sometimes called Development & integrations), choose Custom Code.",
            "Press + Add Custom Code and paste the code.",
            "Under \"Add Code to Pages\", choose All pages. (Pick the exact pages in Circuit11 AI instead.)",
            "Under \"Place Code in\", choose Body - end, then press Apply.",
        ],
        "note": "Wix only allows custom code on a paid plan with a connected domain.",
    },
    {
        "id": "squarespace", "name": "Squarespace",
        "steps": [
            "Open your site and go to Settings > Developer Tools (on older sites: Settings > Advanced).",
            "Choose Code Injection.",
            "Paste the code into the Footer box.",
            "Press Save.",
        ],
        "note": "Code Injection needs a Squarespace plan that includes it (Core or higher on current plans).",
    },
    {
        "id": "shopify", "name": "Shopify",
        "steps": [
            "In Shopify admin, go to Online Store > Themes.",
            "Next to your current theme, press the ... button and choose Edit code.",
            "Under Layout, open theme.liquid.",
            "Find </body> near the bottom and paste the code on the line just above it.",
            "Press Save.",
        ],
        "note": "",
    },
    {
        "id": "webflow", "name": "Webflow",
        "steps": [
            "Open your project's Site settings and go to Custom code.",
            "Paste the code into the Footer code box.",
            "Press Save changes, then publish your site.",
        ],
        "note": "Webflow needs a paid site plan for custom code.",
    },
    {
        "id": "gtm", "name": "Google Tag Manager",
        "steps": [
            "Open your container and go to Tags > New.",
            "Choose Tag Configuration > Custom HTML and paste the code.",
            "Choose Triggering > All Pages.",
            "Save the tag, then press Submit and Publish.",
        ],
        "note": "",
    },
    {
        "id": "other", "name": "Something else / not sure",
        "steps": [
            "Find where your site lets you add code to every page. It's often called Custom code, "
            "Code injection, Footer code, or Tracking code.",
            "Paste the code there, or just before </body> in your site's main template.",
            "Save and publish your site.",
        ],
        "note": "Not sure? Forward this to whoever built or looks after your website.",
    },
]

_BY_ID = {p["id"]: p for p in PLATFORMS}


def platform(pid: str) -> dict | None:
    return _BY_ID.get(pid)


def install_email(platform_id: str, assistant_name: str, snippet: str, panel_url: str) -> tuple[str, str]:
    """Subject and plain-text body for the "Email me the instructions" option."""
    guide = _BY_ID[platform_id]
    name = assistant_name or "your AI assistant"
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(guide["steps"], 1))
    subject = f"How to add {name} to your {guide['name']} site" if platform_id != "other" else \
        f"How to add {name} to your website"
    text = (f"Here's how to put {name} on your website. You only do this once: after that, you choose "
            f"which pages show the chat from Circuit11 AI.\n\n"
            f"The code to paste:\n\n{snippet}\n\n"
            f"Steps for {guide['name']}:\n{steps}\n\n"
            + (f"{guide['note']}\n\n" if guide["note"] else "")
            + f"When you're done, open your website in a browser. Circuit11 AI notices on its own and shows \"Live\" here:\n"
            f"{panel_url}\n\n"
            "Menu names sometimes change. If a step doesn't match what you see, look for a place to add code "
            "to every page, or paste the code just before </body>.")
    return subject, text
