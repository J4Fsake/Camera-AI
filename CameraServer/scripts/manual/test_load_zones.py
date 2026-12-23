import sys
import os

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from app.database.repositories.restricted_zone_repository import RestrictedZoneRepository

data = RestrictedZoneRepository.get_by_camera_id("b457b16c-5bf8-4416-8a20-1650b989e0eb")

print(data)