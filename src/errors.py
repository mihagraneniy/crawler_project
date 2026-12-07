class CrawlerError(Exception):
    """ БАЗОВЫЙ КЛАСС ошибки"""
    def __init__(self, message, url, status):
        super().__init__(message)
        self.url = url
        self.status = status

class TransientError():
    """ Временные ошибки (таймауты, 503, 429) """
    def __init__(self):
        pass

class PermanentError():
    """ Постоянные ошибки (404, 403, 401)"""
    def __init__(self):
        pass


class NetworkError():
    """ Сетевые ошибки (connection refused, DNS)"""
    def __init__(self):
        pass


class ParseError():
    """ Ошибки парсинга"""
    def __init__(self):
        pass