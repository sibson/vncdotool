# A basic RPM packaging for VNCDoTool with Python 3.

Name:           python3-vncdotool
Version:        1.2.0
Release:        0%{?dist}
Summary:        A CLI and Python library to automate and test anything that runs a VNC server
Group:          Development/Languages
License:        MIT
URL:            https://pypi.org/project/vncdotool/
Source0:        https://files.pythonhosted.org/packages/2f/99/c5dfe95a64b203c113735d4bc86428b87ebb1dfc45b7322bdbbaf2b6b06d/vncdotool-%{version}.tar.gz

BuildRoot:      %{_tmppath}/%{name}-%{version}-%{release}-root-%(%{__id_u} -n)

BuildArch:      noarch

BuildRequires:  gcc
BuildRequires:  redhat-rpm-config
BuildRequires:  python3-devel
BuildRequires:  python3-hatchling
Requires:       python3-twisted


%description
A CLI and Python library to automate and test anything that runs a VNC server


%prep
%setup -q -n vncdotool-%{version}

%build
%pyproject_wheel

%install
%pyproject_install

%files
%defattr(-,root,root,-)
#%doc README.txt
%{python3_sitelib}/vncdotool/*.py*
%{python3_sitelib}/vncdotool/__pycache__/*.cpython-3*.py*
%{python3_sitelib}/vncdotool-*.dist-info
/usr/bin/vncdo
/usr/bin/vncdotool
/usr/bin/vnclog
