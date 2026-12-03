import asyncio

from html_parser import HTMLParser


async def main():
    html = """
<html>
<head>
    <title>Broken HTML</title>
<body>
    <h1>Test heading
    <p>First paragraph
    <p>Second paragraph
    <a href="/about">About
    <img src="/image.png">
</body>
</html>
    """

    parser = HTMLParser()

    result = await parser.parse_html(
        html,
        "https://example.com"
    )

    print(result)


if __name__ == "__main__":
    asyncio.run(main())