"""Write services for Corre Cortes.

Everything that changes data on behalf of a client (ChatGPT, a web page, a bot) goes through here, never
through the read-only analytics code. Ingestion from Garmin is a separate path and is not touched.
"""
