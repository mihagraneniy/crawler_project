from async_crawler import AsyncCrawler
import asyncio
from mosgorsud.url_builder import MosGorsudUrlBuilder


async def main():
    crawler = AsyncCrawler(max_concurrent=5)

    #Добавлен URL Builder для генерации ссылок на сайт Мосгорсуда в стиле "Строитель"
    
    builder = MosGorsudUrlBuilder().participant("Яндекс")

    # Генерируем ссылки максимум на 10 страниц
    urls = list(builder.iter_page_urls(start=1, max_pages=10))
    
    results = await crawler.fetch_urls(urls)
    await crawler.close()
    print(f"Загружено {len(results)} страниц")

asyncio.run(main())