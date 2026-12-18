import yaml

def load_yml(path: str):
    with open(path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    return config

def load_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        data = f.read()
    return data