import asyncio
from mosgorsud.url_builder import MosGorsudUrlBuilder
from async_crawler import AsyncCrawler


async def main():
    crawler = AsyncCrawler()
    url_builder = MosGorsudUrlBuilder().participant("Яндекс")
    
    # Генерируем ссылки максимум на 10 страниц
    urls = list(url_builder.iter_page_urls(start=1, max_pages=10)) 
    try:
        tasks = [crawler.fetch_and_parse(url) for url in urls]
        results = await asyncio.gather(*tasks)
        
        # УдалитьОтладка
        print(f"Получено результатов: {len(results)}")
        for result in results:
            print(result)
        # УдалитьОтладка
    finally:
        await crawler.close()


asyncio.run(main())