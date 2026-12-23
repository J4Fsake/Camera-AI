import hashlib

class Helper:
    @staticmethod
    def verify_password(password, hash_pasword):
        hashed = hashlib.sha256(password.encode()).hexdigest()

        return hashed == hash_pasword
