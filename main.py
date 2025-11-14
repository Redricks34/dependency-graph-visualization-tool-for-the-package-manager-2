"""Минимальное CLI-приложение для визуализации графа зависимостей.

Читает настраиваемые параметры из CSV-файла и выводит их в формате ключ-значение.
Демонстрирует обработку ошибок для всех параметров.
"""
import argparse
import ast
import csv
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse
import tomllib


class ConfigError(Exception):
    """Ошибка конфигурации."""


class DependencyError(Exception):
    """Ошибка получения зависимостей."""


def parse_args():
    parser = argparse.ArgumentParser(description="CLI для визуализации графа зависимостей")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config") / "parametrs.csv",
        help="Путь к CSV-файлу конфигурации"
    )
    return parser.parse_args()


def load_config(path):
    if not path.exists():
        raise ConfigError(f"Файл конфигурации '{path}' не найден")

    with open(path, 'r', newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or set(['key', 'value']) - set(reader.fieldnames):
            raise ConfigError("CSV должен содержать столбцы 'key' и 'value'")

        config = {}
        for row in reader:
            key = row.get('key', '').strip()
            value = row.get('value', '').strip()
            if key:
                config[key] = value

    return validate_config(config, path)


def validate_config(config, path):
    # Имя анализируемого пакета
    package_name = config.get('package_name', '').strip()
    if not package_name:
        raise ConfigError(f"[{path}] Отсутствует 'package_name'")

    # URL-адрес репозитория или путь к файлу тестового репозитория
    repo_target = config.get('repo_target', '').strip()
    if not repo_target:
        raise ConfigError(f"[{path}] Отсутствует 'repo_target'")
    if not is_valid_repo_target(repo_target):
        raise ConfigError(f"[{path}] 'repo_target' должен быть валидным URL или существующим путем")

    # Режим работы с тестовым репозиторием
    repo_mode = config.get('repo_mode', '').strip().lower()
    if repo_mode not in ['clone', 'reuse']:
        raise ConfigError(f"[{path}] 'repo_mode' должен быть 'clone' или 'reuse'")

    # Режим вывода зависимостей в формате ASCII-дерева
    ascii_tree_mode = config.get('ascii_tree_mode', '').strip().lower()
    if ascii_tree_mode not in ['compact', 'detailed']:
        raise ConfigError(f"[{path}] 'ascii_tree_mode' должен быть 'compact' или 'detailed'")

    return {
        'package_name': package_name,
        'repo_target': repo_target,
        'repo_mode': repo_mode,
        'ascii_tree_mode': ascii_tree_mode
    }


def is_valid_repo_target(value):
    parsed = urlparse(value)
    if parsed.scheme and parsed.netloc:
        return parsed.scheme in ['http', 'https', 'git', 'ssh']
    path = Path(value)
    return path.exists() and (path.is_dir() or path.is_file())


def get_repo_path(config):
    repo_target = config['repo_target']
    repo_mode = config['repo_mode']

    if repo_mode == 'reuse':
        path = Path(repo_target)
        if not path.exists() or not (path / '.git').exists():
            raise DependencyError(f"Путь '{path}' не является валидным git-репозиторием")
        return path
    elif repo_mode == 'clone':
        parsed = urlparse(repo_target)
        if not (parsed.scheme and parsed.netloc):
            raise DependencyError("Для режима 'clone' repo_target должен быть URL")
        temp_dir = Path('temp_repo')
        temp_dir.mkdir(exist_ok=True)
        temp_path = temp_dir / 'cloned'
        if temp_path.exists():
            shutil.rmtree(temp_path, ignore_errors=True)
        try:
            subprocess.run(['git', 'clone', repo_target, str(temp_path)], check=True, capture_output=True)
            return temp_path
        except subprocess.CalledProcessError as e:
            raise DependencyError(f"Не удалось клонировать репозиторий: {e.stderr.decode()}")
    else:
        raise DependencyError("Неверный repo_mode")


def parse_pyproject_toml(repo_path):
    toml_path = repo_path / 'pyproject.toml'
    if not toml_path.exists():
        return None
    with open(toml_path, 'rb') as f:
        data = tomllib.load(f)
    project = data.get('project', {})
    dependencies = project.get('dependencies', [])
    return dependencies


def parse_graph_file(path):
    deps = {}
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if ':' in line:
                pkg, deps_str = line.split(':', 1)
                pkg = pkg.strip()
                deps_list = [d.strip() for d in deps_str.split(',') if d.strip()]
                deps[pkg] = deps_list
    return deps


def build_graph(deps_dict, start_pkg):
    visited = set()
    graph = {}
    
    def dfs(pkg):
        if pkg in visited:
            return
        visited.add(pkg)
        graph[pkg] = deps_dict.get(pkg, [])
        for dep in deps_dict.get(pkg, []):
            dfs(dep)
    
    dfs(start_pkg)
    return graph


def print_tree(pkg, deps_dict, prefix="", is_last=True, visited=None, mode='compact'):
    if visited is None:
        visited = set()
    marker = "(цикл)" if pkg in visited else ""
    connector = "--" if is_last else "|-"
    print(f"{prefix}{connector} {pkg} {marker}")
    if pkg in visited:
        return
    visited.add(pkg)
    deps = deps_dict.get(pkg, [])
    for i, dep in enumerate(deps):
        new_prefix = prefix + ("  " if is_last else "| ")
        print_tree(dep, deps_dict, new_prefix, i == len(deps)-1, visited.copy(), mode)


def parse_setup_py(repo_path):
    setup_path = repo_path / 'setup.py'
    if not setup_path.exists():
        return None
    with open(setup_path, 'r', encoding='utf-8') as f:
        content = f.read()
    tree = ast.parse(content)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'setup':
            for kw in node.keywords:
                if kw.arg == 'install_requires':
                    if isinstance(kw.value, ast.List):
                        return [elt.s for elt in kw.value.elts if isinstance(elt, ast.Str)]
    return []


def get_dependencies(config):
    repo_target = config['repo_target']
    if Path(repo_target).is_file():
        deps_dict = parse_graph_file(Path(repo_target))
        return deps_dict
    else:
        repo_path = get_repo_path(config)
        dependencies = parse_pyproject_toml(repo_path) or parse_setup_py(repo_path)
        if dependencies is None:
            raise DependencyError("Не найден pyproject.toml или setup.py в репозитории")
        # Для репо, создать dict с package_name
        deps_dict = {config['package_name']: dependencies}
        return deps_dict


def main():
    args = parse_args()
    try:
        config = load_config(args.config)
        print("Загруженные параметры:")
        for key, value in config.items():
            print(f"  {key} = {value}")
        
        # Этап 2: Получить и вывести прямые зависимости
        deps_dict = get_dependencies(config)
        if Path(config['repo_target']).is_file():
            # Этап 3: Построить граф зависимостей
            graph = build_graph(deps_dict, config['package_name'])
            print("\nГраф зависимостей:")
            print_tree(config['package_name'], graph, mode=config['ascii_tree_mode'])
        else:
            # Для репо, вывести прямые
            dependencies = deps_dict.get(config['package_name'], [])
            print("\nПрямые зависимости:")
            for dep in dependencies:
                print(f"  {dep}")
        
        # Очистка временных файлов
        if config['repo_mode'] == 'clone':
            temp_repo_path = Path('temp_repo')
            if temp_repo_path.exists():
                if os.name == 'nt':  # Windows
                    os.system(f'rd /s /q "{temp_repo_path}"')
                    
    except ConfigError as e:
        print(f"Ошибка конфигурации: {e}", file=sys.stderr)
        return 1
    except DependencyError as e:
        print(f"Ошибка получения зависимостей: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Неожиданная ошибка: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())