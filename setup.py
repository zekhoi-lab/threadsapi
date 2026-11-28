from setuptools import setup, find_packages

with open('README.md', 'r', encoding='utf-8') as f:
    long_description = f.read()

setup(
    name='threads-api',
    version='1.3.0',
    description='Unofficial Python client for Meta Threads',
    long_description=long_description,
    long_description_content_type='text/markdown',
    author='Daniel Saad',
    author_email='danielsaad777@gmail.com',
    url='https://github.com/danie1/threads-api',
    packages=find_packages(),
    python_requires='>=3.10',
    install_requires=[
        'curl_cffi>=0.15',
    ],
    extras_require={
        'mobile': [
            'requests>=2.26.0',
            'aiohttp>=3.8.4',
            'cryptography>=41.0.2',
            'instagrapi>=2.0',
            'pillow>=10.0.0',
            'colorama>=0.4.6',
            'pytz>=2023.3',
        ],
    },
    classifiers=[
        'Operating System :: OS Independent',
        'Intended Audience :: Developers',
        'License :: OSI Approved :: MIT License',

        'Programming Language :: Python :: 3.10',
        'Programming Language :: Python :: 3.11',
    ],
)