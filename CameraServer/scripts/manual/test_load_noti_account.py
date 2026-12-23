import sys
import os

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from app.database.repositories.notification_account_repository import NotificationAccountRepository

data = NotificationAccountRepository.get_by_user_id("241ee5e7-cded-426a-ac27-fe018cd0dded")

print(data)