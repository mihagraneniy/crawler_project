class CrawlerError(Exception):
    """ БАЗОВЫЙ КЛАСС ошибки парсинга"""
    def __init__(self):
        pass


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