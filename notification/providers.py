import logging

logger = logging.getLogger('sebasetu.sms')


class ConsoleSmsProvider:
    def send(self, to, body, message_id):
        logger.info('SMS #%s to %s: %s', message_id, to, body)
