#!/usr/bin/env bash

# This will pull the infrastructure module and install it
# curl -sSL --retry 5 https://github.com/pivotal-energy-solutions/rc-files/raw/master/bin/get-infrastructure.sh | sh -s -- -a axis -c gamma -vvv
# curl -sSL --retry 5 https://github.com/pivotal-energy-solutions/rc-files/raw/master/bin/get-infrastructure.sh | sh -s -- -a axis --rabbitmq -vvv

if ! [ -x "$(command -v sudo)" ]; then
    echo 'Error: sudo is not installed.' >&2
    exit 1
fi

# pip puts the infrastructure scripts (create_or_update_ami.py and the rest) in /usr/local/bin.
# `sudo -iu pivotal` in an SSM session leaves it off PATH; the old ssh login added it.
case ":$PATH:" in
    *:/usr/local/bin:*) ;;
    *) PATH="/usr/local/bin:$PATH"; export PATH;;
esac

# No AWS keys and no SSH agent are needed: run this in an SSM session (`masterimage`, then
# `sudo -iu pivotal`). AWS calls use the host's instance role, and GitHub is reached with the
# deployment token from Secrets Manager, read through that role.
#
# Pin the tensor-infrastructure release with INFRASTRUCTURE_REF (a tag); without it the latest
# GitHub release is used, never master:
#   curl -sSL --retry 5 https://github.com/pivotal-energy-solutions/rc-files/raw/master/bin/get-infrastructure.sh | INFRASTRUCTURE_REF=3.2.0 sh -s -- -a axis -c production -vv

PYTHON_VERSION=3.14.4
PYTHON_BASE_VERSION=`echo ${PYTHON_VERSION} | cut -d "." -f 1-2`
OLD_PYTHON_VERSION=3.13

# Uninstall old Python 3.13 if it exists
if [ -x "$(command -v python${OLD_PYTHON_VERSION})" ]; then
    echo "Removing old Python ${OLD_PYTHON_VERSION}..."
    # Remove alternatives for old Python
    sudo update-alternatives --remove python${OLD_PYTHON_VERSION} /usr/local/bin/python${OLD_PYTHON_VERSION} 2>/dev/null || true
    sudo update-alternatives --remove pydoc${OLD_PYTHON_VERSION} /usr/local/bin/pydoc${OLD_PYTHON_VERSION} 2>/dev/null || true
    sudo update-alternatives --remove pip${OLD_PYTHON_VERSION} /usr/local/bin/pip${OLD_PYTHON_VERSION} 2>/dev/null || true
    # Remove old Python installation from /usr/local
    sudo rm -f /usr/local/bin/python${OLD_PYTHON_VERSION}
    sudo rm -f /usr/local/bin/python${OLD_PYTHON_VERSION}m
    sudo rm -f /usr/local/bin/pydoc${OLD_PYTHON_VERSION}
    sudo rm -f /usr/local/bin/pip${OLD_PYTHON_VERSION}
    sudo rm -f /usr/local/bin/idle${OLD_PYTHON_VERSION}
    sudo rm -f /usr/local/bin/2to3-${OLD_PYTHON_VERSION}
    sudo rm -rf /usr/local/lib/python${OLD_PYTHON_VERSION}
    sudo rm -rf /usr/local/include/python${OLD_PYTHON_VERSION}
    sudo rm -rf /usr/local/include/python${OLD_PYTHON_VERSION}m
    echo "Old Python ${OLD_PYTHON_VERSION} removed."
fi

if ! [ -x "$(command -v python${PYTHON_BASE_VERSION})" ]; then
    echo "Python ${PYTHON_VERSION} is not installed."
    sudo yum groups mark install "Development Tools"
    sudo yum -y groupinstall "Development Tools"
    sudo yum -y install openssl-libs openssl-devel bzip2-devel zlib \
      zlib-devel libffi-devel dbus-glib-devel readline-devel sqlite-devel \
      tk-devel xz-devel expat-devel libuuid-devel gdbm-libs  wget git nmap-ncat which wget
    # Build up Python $PYTHON_VERSION
    cd /usr/src || echo "Unable to cd to /usr/src"
    sudo wget https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tgz
    sudo tar xzf Python-${PYTHON_VERSION}.tgz
    cd /usr/src/Python-${PYTHON_VERSION}  || echo "Unable to cd to /usr/src/Python-${PYTHON_VERSION}"
    sudo ./configure --enable-optimizations
    sudo make < /dev/null
    sudo make install < /dev/null
    cd /usr/src || echo "Unable to cd to /usr/src"
    sudo rm -rf /usr/src/Python-${PYTHON_VERSION}
    sudo rm -f /usr/src/Python-${PYTHON_VERSION}.tgz
fi

# Build up Python PYTHON_BASE_VERSION Links so it's easy to find it
sudo update-alternatives --install /usr/bin/python${PYTHON_BASE_VERSION} python${PYTHON_BASE_VERSION} /usr/local/bin/python${PYTHON_BASE_VERSION} 1
sudo update-alternatives --install /usr/bin/pydoc${PYTHON_BASE_VERSION} pydoc${PYTHON_BASE_VERSION} /usr/local/bin/pydoc${PYTHON_BASE_VERSION} 1
sudo update-alternatives --install /usr/bin/pip${PYTHON_BASE_VERSION} pip${PYTHON_BASE_VERSION} /usr/local/bin/pip${PYTHON_BASE_VERSION} 1

#sudo update-alternatives --install /usr/bin/python3 python3 /usr/local/bin/python${PYTHON_BASE_VERSION} 1
#sudo update-alternatives --set python3 /usr/local/bin/python${PYTHON_BASE_VERSION}
#sudo update-alternatives --install /usr/bin/pydoc3 pydoc3 /usr/local/bin/pydoc${PYTHON_BASE_VERSION} 1 > /dev/null 2>&1
#sudo update-alternatives --set pydoc3 /usr/local/bin/pydoc${PYTHON_BASE_VERSION}
#
#sudo update-alternatives --install /usr/bin/pip3 pip3 /usr/local/bin/pip${PYTHON_BASE_VERSION} 1 > /dev/null 2>&1
#sudo update-alternatives --set pip3 /usr/local/bin/pip${PYTHON_BASE_VERSION}
#
#sudo update-alternatives --install /usr/bin/pip pip /usr/local/bin/pip${PYTHON_BASE_VERSION} 1
#sudo update-alternatives --set pip /usr/local/bin/pip${PYTHON_BASE_VERSION}
#
#sudo update-alternatives --set python /usr/bin/python3

echo "Python ${PYTHON_VERSION} is installed."

if ! [ -x "$(command -v git)" ]; then
    echo "Git is not Installing"
    sudo yum install -y git
fi


# Update pip and install pipenv and uwsgi
sudo -HE /usr/bin/pip${PYTHON_BASE_VERSION} install --root-user-action=ignore -q --upgrade pip  || echo "Unable to upgrade pip"
sudo -HE /usr/bin/pip${PYTHON_BASE_VERSION} install --root-user-action=ignore -q --upgrade virtualenv || echo "Unable to upgrade virtualenv"
sudo -HE /usr/bin/pip${PYTHON_BASE_VERSION} install --root-user-action=ignore -q --upgrade uwsgi || echo "Unable to upgrade uwsgi"
sudo -HE /usr/bin/pip${PYTHON_BASE_VERSION} install --root-user-action=ignore -q --upgrade dbus-python==1.2.18 || echo "Unable to upgrade dbus-python"

# Install tensor-infrastructure at a pinned release, over https with the deployment token.
PIP="pip${PYTHON_BASE_VERSION}"
PY="python${PYTHON_BASE_VERSION}"
SUDO="sudo -HE"
if [ "$(id -u)" = 0 ]; then SUDO=""; PIP_ROOT=""; else PIP_ROOT="--root-user-action=ignore"; fi

$SUDO "$PIP" install $PIP_ROOT -qq --upgrade boto3 || { echo "Unable to install boto3"; exit 1; }

GITHUB_TOKEN_VALUE=$("$PY" - <<'PYTHON'
import json, os
import boto3
region = os.environ.get("EC2_REGION") or "us-west-2"
secret = os.environ.get("DEPLOYMENT_KEY_SECRET") or "axis/deployment_key"
value = boto3.client("secretsmanager", region_name=region).get_secret_value(SecretId=secret)
print(json.loads(value["SecretString"])["token"])
PYTHON
) || { echo "Unable to read the deployment token with this host's instance role"; exit 1; }

INFRASTRUCTURE_REF="${INFRASTRUCTURE_REF:-$(GITHUB_TOKEN_VALUE="$GITHUB_TOKEN_VALUE" "$PY" - <<'PYTHON'
import json, os, urllib.request
request = urllib.request.Request(
    "https://api.github.com/repos/pivotal-energy-solutions/tensor-infrastructure/releases/latest",
    headers={"Authorization": "token " + os.environ["GITHUB_TOKEN_VALUE"]},
)
print(json.load(urllib.request.urlopen(request))["tag_name"])
PYTHON
)}"
if [ -z "$INFRASTRUCTURE_REF" ]; then echo "Unable to find the latest tensor-infrastructure release"; exit 1; fi
echo "Installing tensor-infrastructure ${INFRASTRUCTURE_REF}"

# The token goes to git as an http header through the environment, never on a command line.
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0="http.https://github.com/.extraheader"
GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GITHUB_TOKEN_VALUE" | base64 -w0)"
export GIT_CONFIG_VALUE_0
unset GITHUB_TOKEN_VALUE

$SUDO "$PIP" uninstall $PIP_ROOT -qq infrastructure -y
$SUDO "$PIP" install $PIP_ROOT -qq --upgrade --no-cache-dir \
  "infrastructure @ git+https://github.com/pivotal-energy-solutions/tensor-infrastructure@${INFRASTRUCTURE_REF}" \
  || { c=$?; echo "Issue installing tensor-infrastructure ${INFRASTRUCTURE_REF}"; exit $c; }
unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0
echo "tensor-infrastructure ${INFRASTRUCTURE_REF} installed"

if [ "$(id -u)" = 0 ]; then
  [ -f ~/.env ] || touch ~/.env
else
  [ -f /root/.env ] || sudo touch /root/.env
fi

echo "Starting Create or Update AMI"
create_or_update_ami.py "$@"

if [ $? -eq 0 ] ; then
    echo ""
    echo ""
    echo " Install Complete!!"
    echo ""
    echo ""
    read -p "Shall we remove it [Yn]:" ans_yn
    case "$ans_yn" in
        [Yy]) create_or_update_ami.py -r --no-verify "$@";;

         *) exit 3;;
    esac
else
  echo "This FALILED!! -- NOT GOOD!"
fi