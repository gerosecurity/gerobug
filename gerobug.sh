#!/bin/bash

cd "$(dirname "$(readlink -f "$0")")" || exit 1

echo "
 ______     ______     ______     ______     ______     __  __     ______    
/\  ___\   /\  ___\   /\  == \   /\  __ \   /\  == \   /\ \/\ \   /\  ___\   
\ \ \__ \  \ \  __\   \ \  __<   \ \ \/\ \  \ \  __<   \ \ \_\ \  \ \ \__ \  
 \ \_____\  \ \_____\  \ \_\ \_\  \ \_____\  \ \_____\  \ \_____\  \ \_____\ 
  \/_____/   \/_____/   \/_/ /_/   \/_____/   \/_____/   \/_____/   \/_____/ 
                                                                             
"
echo "================================================================================"
echo "Gerobug v4.0 (Last Update: 29 OCT 2026)"
echo "================================================================================"
echo ""
echo "Hello there..."
echo "My name is Gero and I am here to help :)"
echo "How can I help?"
echo "   1) INSTALL"
echo "   2) UPDATE"
echo "   3) RESTART"
echo "   4) RENEW SSL"
echo "   5) EXIT"
until [[ $ACTION =~ ^[1-5]$ ]]; do
    read -rp "Your choice [1-5]: " -e ACTION
done
echo ""
echo "================================================================================"
case $ACTION in
1)
    echo "---------------------------------"
    echo "Welcome to the Gerobug Installer!"
    echo "---------------------------------"
    echo "I need to ask you a few questions before starting the setup :)"
    echo ""

    # Detect Public IPv4
    truncate -s 0 ./gerobug_dashboard/gerobug_host
    IP=$(ip -4 addr | sed -ne 's|^.* inet \([^/]*\)/.* scope global.*$|\1|p' | head -1)
    echo "Server Public IP : $IP"
    echo "Is it correct?"
    echo "   1) YES"
    echo "   2) NO"
    until [[ $CHOICE =~ ^[1-2]$ ]]; do
        read -rp "Your choice [1-2]: " -e CHOICE
    done
    case $CHOICE in
    1)
        CHOICE="Y"
        ;;
    2)
        CHOICE="N"
        ;;
    esac

    if [[ $CHOICE == "Y" ]]; then
        echo $IP >> ./gerobug_dashboard/gerobug_host
    else
        IP=''
        rx='([1-9]?[0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])'
        while [[ ! $IP =~ ^$rx\.$rx\.$rx\.$rx$ ]]; do
            read -p "Enter Public / Primary IP: " IP
        done
        echo $IP >> ./gerobug_dashboard/gerobug_host
    fi
    echo ""

    # Detect Internal IPv4
    IP=$(ip -4 addr | sed -ne 's|^.* inet \([^/]*\)/.* scope global.*$|\1|p' | head -2 | tail -1)
    echo "Server Internal IP : $IP"
    echo "Is it correct?"
    echo "   1) YES"
    echo "   2) NO"
    until [[ $CHOICE =~ ^[1-2]$ ]]; do
        read -rp "Your choice [1-2]: " -e CHOICE
    done
    case $CHOICE in
    1)
        CHOICE="Y"
        ;;
    2)
        CHOICE="N"
        ;;
    esac

    if [[ $CHOICE == "Y" ]]; then
        echo $IP >> ./gerobug_dashboard/gerobug_host
    else
        IP=''
        rx='([1-9]?[0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])'
        while [[ ! $IP =~ ^$rx\.$rx\.$rx\.$rx$ ]]; do
            read -p "Enter Internal / Secondary IP (example: 127.0.0.1): " IP
        done
        echo $IP >> ./gerobug_dashboard/gerobug_host
    fi
    echo ""

    echo "Do you have a domain that you want to use?"
    echo "example: demo.gerobug.com"
    echo "   1) YES (I will help to implement HTTPS using lets encrypt for you)"
    echo "   2) NO  (Gerobug will use HTTP instead of HTTPS) [NOT RECOMMENDED FOR PRODUCTION]"
    until [[ $HAVE_DOMAIN =~ ^[1-2]$ ]]; do
        read -rp "Your choice [1-2]: " -e HAVE_DOMAIN
    done
    case $HAVE_DOMAIN in
    1)
        DOMAIN="Y"
        ;;
    2)
        DOMAIN="N"
        ;;
    esac

    # CLEAR DEFAULT CONFIG
    DEFAULT=./nginx/default.conf
    if [[ -f "$DEFAULT" ]]; then
        rm ./nginx/default.conf
    fi

    RX='^([a-zA-Z0-9-]{1,61}[a-zA-Z0-9])\.([a-zA-Z]{2,6}|[a-zA-Z0-9-]{2,30})\.([a-zA-Z]{2,8}(\.[a-zA-Z]{2,3})?)$'
    if [[ $DOMAIN == "Y" ]]; then
        # READ DOMAIN
        while [[ ! "$GEROBUG_HOST" =~ $RX ]]; do
            read -p "Enter your domain (example: www.gerobug.com): " GEROBUG_HOST
        done
        echo $GEROBUG_HOST >> ./gerobug_dashboard/gerobug_host

        # CREATE CLEAN HTTPS CONFIG
        cp ./nginx/default.https.conf ./nginx/default.conf

        # REPLACE DOMAIN NAME
        sed -i "s/{\$DOMAIN}/$GEROBUG_HOST/g" ./nginx/default.conf

        # CHECK DOCKET INSTALLATION
        if command -v docker > /dev/null 2>&1 && docker compose version > /dev/null 2>&1; then
            echo -e "\n================================"
            echo "Docker is already installed, skipping Docker setup."
            echo "================================"

            if ! docker info > /dev/null 2>&1 && ! sudo docker info > /dev/null 2>&1; then
                echo "The Docker service is not running, starting it..."
                sudo systemctl enable --now docker
                if ! docker info > /dev/null 2>&1 && ! sudo docker info > /dev/null 2>&1; then
                    echo "Docker is installed but its service could not be started. Start Docker and run the installer again."
                    exit 1
                fi
            fi

        elif [ -x "$(command -v docker)" ]; then
            echo -e "\n================================"
            echo "UPDATING DOCKER"
            echo "================================"

            # Add Docker's official GPG key:
            sudo install -m 0755 -d /etc/apt/keyrings
            sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
            sudo chmod a+r /etc/apt/keyrings/docker.asc

            # Add the repository to Apt sources:
            echo \
            "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu \
            $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
            sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

            sudo apt-get update
            sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

            sudo systemctl enable --now docker

        else
            echo -e "\n================================"
            echo "INSTALLING DOCKER"
            echo "================================"

            # Add Docker's official GPG key:
            sudo install -m 0755 -d /etc/apt/keyrings
            sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
            sudo chmod a+r /etc/apt/keyrings/docker.asc

            # Add the repository to Apt sources:
            echo \
            "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu \
            $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
            sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

            sudo apt-get update
            sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

            sudo systemctl enable --now docker
        fi
        
        # RUN CERTBOT
        echo -e "\n================================"
        echo "SETTING UP HTTPS"
        echo "================================"
        mkdir -p /var/www/letsencrypt
        chmod -R 755 /var/www/letsencrypt

        docker run -it --rm -p 80:80 --name certbot \
        -v "/etc/letsencrypt:/etc/letsencrypt" \
        -v "/var/lib/letsencrypt:/var/lib/letsencrypt" \
        certbot/certbot certonly --standalone -d $GEROBUG_HOST

        echo "Auto Renew using Certbot?"
        echo "   1) YES (A monthly cronjob will be added)"
        echo "   2) NO  (Renew manually using this script)"
        until [[ $AUTO_RENEW =~ ^[1-2]$ ]]; do
            read -rp "Your choice [1-2]: " -e AUTO_RENEW
        done
        case $AUTO_RENEW in
        1)
            AUTO="Y"
            ;;
        2)
            AUTO="N"
            ;;
        esac
        echo ""

        if [[ $AUTO == "Y" ]]; then
            echo "0 2 1 * * $(pwd)/cron/renew_certbot.sh >> $(pwd)/log/renew_certbot.log 2>&1" | sudo crontab -
        fi
        echo ""

    else
        echo "Gerobug will not implement HTTPS [NOT RECOMMENDED FOR PRODUCTION]"
        echo "A domain is required to setup HTTPS"
        echo ""
        echo "Run this script again later when you have a domain to setup HTTPS"
        echo "or you can change the nginx config manually"
        
        # CREATE CLEAN HTTP CONFIG
        cp ./nginx/default.http.conf ./nginx/default.conf
    fi
    echo ""


    echo "Do you have a VPN Server on the network?"
    echo "   1) YES (Gerobug Dashboard will only accept connection from internal IP)"
    echo "   2) NO  (Gerobug Dashboard will be accessible from public) [NOT RECOMMENDED FOR PRODUCTION]"
    until [[ $HAVE_VPN =~ ^[1-2]$ ]]; do
        read -rp "Your choice [1-2]: " -e HAVE_VPN
    done
    case $HAVE_VPN in
    1)
        VPN="Y"
        ;;
    2)
        VPN="N"
        ;;
    esac
    echo ""

    if [[ $VPN == "N" ]]; then
        echo "Gerobug Dashboard will be accessible from public connection"
        echo "[WARNING] THIS IS NOT RECOMMENDED FOR PRODUCTION SERVER!"
        sed -i '/^.*allow   .*/s/^/#/g' ./nginx/default.conf
        sed -i '/^.*deny   .*/s/^/#/g' ./nginx/default.conf
    else
        echo "Gerobug Dashboard will only accept connection from INTERNAL IP"
        echo "So a VPN Server will be required"
        echo "If you face any trouble, read the documentation :)"
        sed -i '/^#.*allow   .*/s/^#//' ./nginx/default.conf
        sed -i '/^#.*deny   .*/s/^#//' ./nginx/default.conf
    fi
    echo ""

    echo "Okay, that was all I needed. We are ready to setup Gerobug server now."
    read -n1 -r -p "Press any key to continue..."
    echo -e "================================================================================\n"


    echo -e "\n================================"
    echo "CHECK AND INSTALL PREREQUISITES"
    echo "================================"
    sudo apt-get update
    sudo apt-get install -y ca-certificates curl python3 libmagic-dev

    # CHECK DOCKET INSTALLATION
    if command -v docker > /dev/null 2>&1 && docker compose version > /dev/null 2>&1; then
        echo -e "\n================================"
        echo "Docker is already installed, skipping Docker setup."
        echo "================================"

        if ! docker info > /dev/null 2>&1 && ! sudo docker info > /dev/null 2>&1; then
            echo "The Docker service is not running, starting it..."
            sudo systemctl enable --now docker
            if ! docker info > /dev/null 2>&1 && ! sudo docker info > /dev/null 2>&1; then
                echo "Docker is installed but its service could not be started. Start Docker and run the installer again."
                exit 1
            fi
        fi

    elif [ -x "$(command -v docker)" ]; then
        echo -e "\n================================"
        echo "UPDATING DOCKER"
        echo "================================"
        
        # Add Docker's official GPG key:
        sudo install -m 0755 -d /etc/apt/keyrings
        sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
        sudo chmod a+r /etc/apt/keyrings/docker.asc

        # Add the repository to Apt sources:
        echo \
        "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu \
        $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
        sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

        sudo apt-get update
        sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

        sudo systemctl enable --now docker

    else
        echo -e "\n================================"
        echo "INSTALLING DOCKER"
        echo "================================"

        # Add Docker's official GPG key:
        sudo install -m 0755 -d /etc/apt/keyrings
        sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
        sudo chmod a+r /etc/apt/keyrings/docker.asc

        # Add the repository to Apt sources:
        echo \
        "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu \
        $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
        sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

        sudo apt-get update
        sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

        sudo systemctl enable --now docker
    fi


    echo -e "\n=============================="
    echo "CREATE SECRET FILES"
    echo "=============================="

    if [ ! -d ./gerobug_dashboard/secrets ]; then
        echo '[LOG] Creating New Secret Folder...'
        mkdir ./gerobug_dashboard/secrets
        mkdir ./gerobug_web/secrets
    fi

    if [ ! -f ./gerobug_dashboard/secrets/db_secret.env ]; then
        echo '[LOG] Creating New DB Secret...'
        POSTGRES_PASSWORD=$(tr -dc 'A-Za-z0-9!#$%&*?@' </dev/urandom | head -c 30)
        export POSTGRES_PASSWORD
        echo "POSTGRES_PASSWORD='$POSTGRES_PASSWORD'" > ./gerobug_dashboard/secrets/db_secret.env
        cp  ./gerobug_dashboard/secrets/db_secret.env ./gerobug_web/secrets/db_secret.env
    fi

    if [ ! -f ./gerobug_dashboard/secrets/gerobug_secret.env ]; then
        echo '[LOG] Creating New Gerobug Secret...'
        DJANGO_SUPERUSER_PASSWORD=$(tr -dc 'A-Za-z0-9!#$%&*?@' </dev/urandom | head -c 30)
        export DJANGO_SUPERUSER_PASSWORD
        echo "DJANGO_SUPERUSER_PASSWORD='$DJANGO_SUPERUSER_PASSWORD'" > ./gerobug_dashboard/secrets/gerobug_secret.env
    fi

    if ! grep -q "FIELD_ENCRYPTION_KEY" ./gerobug_dashboard/secrets/gerobug_secret.env 2>/dev/null; then
        echo '[LOG] Generating FIELD_ENCRYPTION_KEY...'
        FIELD_ENCRYPTION_KEY=$(python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())" 2>/dev/null || openssl rand -base64 32 | tr '+/' '-_')
        echo "FIELD_ENCRYPTION_KEY='$FIELD_ENCRYPTION_KEY'" >> ./gerobug_dashboard/secrets/gerobug_secret.env
    fi

    echo -e "\n=============================="
    echo "BUILDING GEROBUG"
    echo "=============================="

    docker compose up --build --force-recreate -d


    echo -e "\n=============================="
    echo "VIEWING GEROBUG LOG"
    echo "=============================="

    echo "(To Exit The Log Viewer, Use Ctrl + C)"
    docker compose logs -f
    ;;

2)
    echo "=========================="
    echo "Gerobug Updater"
    echo -e "==========================\n"

    rx='(Y|N)'
    while [[ ! $ANS =~ ^$rx$ ]]; do
        echo "Want to Update Gerobug? (Y/N)"
        read ANS
        echo
    done

    if [[ $ANS == "N" ]]; then
        echo "Good bye, have a good day."
        exit 1
    fi
    ANS=''

    GEROBUG_DASHBOARD=$(docker compose ps -q dashboard)

    if [[ $(echo "$GEROBUG_DASHBOARD" | grep -c .) -gt 1 ]]; then
        echo "More than one dashboard container matched. Update stopped; nothing was changed."
        exit 1
    fi

    if [[ $GEROBUG_DASHBOARD == "" ]]; then
        echo "No running Gerobug container found, use INSTALL instead"
        exit 1
    fi

    if ! docker cp $GEROBUG_DASHBOARD:/src/report_files gerobug_dashboard; then
        echo "Could not copy the report files out of the running dashboard. Update stopped; nothing was changed."
        exit 1
    fi

    echo -e "\n=========================="
    echo "PULL LATEST UPDATES"
    echo "=========================="
    GEROBUG_COPIED=(gerobug_web/static/logo.png gerobug_dashboard/static/logo.png gerobug_dashboard/static/templates gerobug_dashboard/gerobug_host gerobug_dashboard/gerocert/cert_signature)
    GEROBUG_EXCLUDES=()
    for f in "${GEROBUG_COPIED[@]}"; do
        GEROBUG_EXCLUDES+=(":(exclude)$f")
    done
    if [[ -n $(git status --porcelain --untracked-files=no -- . "${GEROBUG_EXCLUDES[@]}") ]]; then
        echo "These local changes would block the update:"
        git status --short --untracked-files=no -- . "${GEROBUG_EXCLUDES[@]}"
        echo "Commit or move them away, then run UPDATE again. Nothing was changed."
        exit 1
    fi

    GEROBUG_BRANCH=$(git rev-parse --abbrev-ref HEAD)
    [[ "$GEROBUG_BRANCH" == "HEAD" ]] && GEROBUG_BRANCH=main
    if ! git fetch origin "$GEROBUG_BRANCH"; then
        echo "Could not fetch $GEROBUG_BRANCH. Nothing was changed."
        exit 1
    fi

    GEROBUG_PG_DATA=$(docker compose exec -T db cat /var/lib/postgresql/data/PG_VERSION 2>/dev/null | tr -d '\r\n')
    GEROBUG_PG_IMAGE=$(git show "origin/$GEROBUG_BRANCH:docker-compose.yml" | grep -oE "postgres:[0-9]+" | head -1 | cut -d: -f2)
    if [[ -n $GEROBUG_PG_DATA && -n $GEROBUG_PG_IMAGE && $GEROBUG_PG_DATA != "$GEROBUG_PG_IMAGE" ]]; then
        echo "The database was created by PostgreSQL $GEROBUG_PG_DATA, but the new version runs PostgreSQL $GEROBUG_PG_IMAGE."
        echo "Nothing was changed. Follow \"Database version\" in the Upgrading guide, then run UPDATE again."
        exit 1
    fi

    GEROBUG_SAVED="update_backup/$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$GEROBUG_SAVED"
    for f in "${GEROBUG_COPIED[@]}"; do
        [[ -e "$f" ]] && cp -r --parents "$f" "$GEROBUG_SAVED/"
    done
    git checkout -- "${GEROBUG_COPIED[@]}"
    echo "Your logo, templates and host file are saved in $GEROBUG_SAVED and are copied back from the running container."

    if ! git merge --ff-only "origin/$GEROBUG_BRANCH"; then
        cp -r "$GEROBUG_SAVED/." .
        echo "Could not pull the latest $GEROBUG_BRANCH. Gerobug was not rebuilt and is still running the previous version."
        exit 1
    fi
    sleep 1

    echo -e "\n=========================="
    echo "BACKUP CURRENT FILES"
    echo "=========================="
    docker cp $GEROBUG_DASHBOARD:/src/static/logo.png gerobug_web/static/ || true
    docker cp $GEROBUG_DASHBOARD:/src/static/logo.png gerobug_dashboard/static/ || true
    docker cp $GEROBUG_DASHBOARD:/src/static/templates gerobug_dashboard/static/ || true
    docker cp $GEROBUG_DASHBOARD:/src/gerobug_host gerobug_dashboard || true
    docker cp $GEROBUG_DASHBOARD:/src/gerocert/cert_signature gerobug_dashboard/gerocert/ || true
    echo "Your logo, templates, report files, host file and certificate signature are copied out of the running container."

    sleep 1

    echo -e "\n=========================="
    echo "STOPPING CURRENT PROCESS"
    echo "=========================="
    docker compose down
    docker volume rm $(docker volume ls --filter name=$(basename "$PWD")_static-content -q)
    sleep 1

    echo -e "\n=========================="
    echo "REBUILD UPDATES"
    echo "=========================="
    docker compose up --build --force-recreate -d
    sleep 3

    echo -e "\n=========================="
    echo "UPDATING SAMPLE FILES"
    echo "=========================="
    GEROBUG_DASHBOARD=$(docker compose ps -q dashboard)
    GEROBUG_WEB=$(docker compose ps -q web)
    docker cp gerobug_dashboard/static/sample $GEROBUG_DASHBOARD:/src/static/
    docker cp gerobug_web/static/sample $GEROBUG_WEB:/src/static/

    echo -e "\n=============================="
    echo "VIEWING GEROBUG LOG"
    echo "=============================="

    echo "(To Exit The Log Viewer, Use Ctrl + C)"
    docker compose logs -f
    ;;

3)
    echo "=========================="
    echo "Gerobug Restarter"
    echo -e "==========================\n"

    rx='(Y|N)'
    while [[ ! $ANS =~ ^$rx$ ]]; do
        echo "Want to Restart Gerobug? (Y/N)"
        read ANS
        echo
    done

    if [[ $ANS == "N" ]]; then
        echo "Good bye, have a good day."
        exit 1
    fi

    echo -e "\n=========================="
    echo "BACKUP CURRENT FILES"
    echo "=========================="
    GEROBUG_DASHBOARD=$(docker compose ps -q dashboard)
    if [[ $(echo "$GEROBUG_DASHBOARD" | grep -c .) -gt 1 ]]; then
        echo "More than one dashboard container matched. Restart stopped; nothing was changed."
        exit 1
    fi
    if [[ $GEROBUG_DASHBOARD == "" ]]; then
        echo "No running Gerobug container found, nothing to copy out."
    else
        docker cp $GEROBUG_DASHBOARD:/src/static/logo.png gerobug_web/static/ || true
        docker cp $GEROBUG_DASHBOARD:/src/static/logo.png gerobug_dashboard/static/ || true
        docker cp $GEROBUG_DASHBOARD:/src/static/templates gerobug_dashboard/static/ || true
        if ! docker cp $GEROBUG_DASHBOARD:/src/report_files gerobug_dashboard; then
            echo "Could not copy the report files out of the running dashboard. Restart stopped; nothing was changed."
            exit 1
        fi
        docker cp $GEROBUG_DASHBOARD:/src/gerobug_host gerobug_dashboard || true
        docker cp $GEROBUG_DASHBOARD:/src/gerocert/cert_signature gerobug_dashboard/gerocert/ || true
        echo "Your logo, templates, report files, host file and certificate signature are copied out of the running container."
    fi
    sleep 1

    echo -e "\n=========================="
    echo "STOPPING CURRENT PROCESS"
    echo "=========================="
    docker compose down
    sleep 1

    echo -e "\n=========================="
    echo "REBUILD UPDATES"
    echo "=========================="
    docker compose up --build --force-recreate -d
    sleep 1

    echo -e "\n=============================="
    echo "VIEWING GEROBUG LOG"
    echo "=============================="

    echo "(To Exit The Log Viewer, Use Ctrl + C)"
    docker compose logs -f
    ;;

4)
    echo "=========================="
    echo "Gerobug SSL Renew"
    echo -e "==========================\n"

    rx='(Y|N)'
    while [[ ! $ANS =~ ^$rx$ ]]; do
        echo "Want to Renew Gerobug SSL Certificate? (Y/N)"
        read ANS
        echo
    done

    if [[ $ANS == "N" ]]; then
        echo "Good bye, have a good day."
        exit 1
    fi

    docker run -it --rm -p 8888:80 --name certbot \
            -v "/etc/letsencrypt:/etc/letsencrypt" \
            -v "/var/lib/letsencrypt:/var/lib/letsencrypt" \
            -v "/var/www/letsencrypt:/var/www/letsencrypt" \
            certbot/certbot certonly --webroot -w /var/www/letsencrypt \
            -d $(tail -n 1 gerobug_dashboard/gerobug_host)

    # nginx keeps the old cert in memory until reloaded
    docker compose exec nginx nginx -s reload && echo "nginx reloaded with the new certificate."
    ;;

5)
    echo "Good bye, have a good day."
    exit 1
    ;;
esac
